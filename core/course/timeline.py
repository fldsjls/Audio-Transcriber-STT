"""Prepare, review and search timestamped text and visual media evidence."""

import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import tempfile
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import nullcontext
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from uuid import uuid4

import numpy as np

from ..video_frames import frames_at_times, playback_origin, presentation_time, primary_video_stream, seek_before
from ..video_index import apply_rotation, mov_rotation
from .input import source_identity


TIMELINE_VERSION = 1
SAMPLE_PERIOD = 0.25
FILL_PERIOD = 90.0
CHAPTER_PERIOD = 180.0
THUMB_WIDTH = 192
THUMB_HEIGHT = 112
CJK = re.compile(r"[\u3400-\u9fff]+")
LATIN_WORD = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
VISUAL_CUES = ("看图", "见图", "见表", "结构图", "接线图", "电路图", "流程图", "图示", "这一页", "参数表")


def _signature(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalize_segments(segments):
    values = []
    for item in segments:
        start, end = float(item["start"]), float(item["end"])
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end):
            raise ValueError("字幕包含无效时间范围。")
        text = str(item["text"] or "").strip()
        if text:
            values.append({"start": start, "end": end, "text": text})
    values.sort(key=lambda item: (item["start"], item["end"]))
    return [{"id": f"S{i:05d}", **item} for i, item in enumerate(values, 1)]


def _ocr_version():
    if not all(importlib.util.find_spec(name) for name in ("rapidocr", "onnxruntime")):
        return None
    try:
        return version("rapidocr")
    except PackageNotFoundError:
        return "installed"


def _cancel(cancel_check):
    if cancel_check and cancel_check():
        raise RuntimeError("课程准备已取消。")


def load_cached_timeline(media_path, output_dir, *, source_stamp=None):
    """Return a usable video or text-only timeline for the same source and asset."""
    output = Path(output_dir).resolve()
    try:
        with (output / "timeline.json").open(encoding="utf-8") as handle:
            data = json.load(handle)
        if data["version"] != TIMELINE_VERSION or not isinstance(data["cache_key"], str):
            return None
        media = Path(media_path).resolve(strict=True)
        asset = source_identity(media)
        stamp = asset if source_stamp is None else source_stamp
        if (data["source_stamp"] != stamp or data.get("asset_stamp", data["source_stamp"]) != asset
                or Path(data["source"]) != media):
            return None
        if not isinstance(data["segments"], list) or not isinstance(data["chapters"], list):
            return None
        if not isinstance(data["frames"], list) or not isinstance(data["recommended_frame_ids"], list):
            return None
        if data["ocr_status"] not in ("ready", "partial", "unavailable"):
            return None
        if not math.isfinite(data["duration"]) or data["duration"] <= 0:
            return None
        media_kind = data.get("media_kind", "video")
        if media_kind == "audio":
            if not data["segments"] or data["frames"] or data["chapters"] or data["recommended_frame_ids"]:
                return None
            if _normalize_segments(data["segments"]) != data["segments"]:
                return None
        elif media_kind != "video" or not data["frames"]:
            return None
        for frame in data["frames"]:
            image = (output / frame["path"]).resolve()
            if not image.is_relative_to(output) or not image.is_file():
                return None
        if any("ocr_context" not in frame for frame in data["frames"]):
            data["recommended_frame_ids"] = _recommended(data["frames"], data["segments"], data["ocr_status"])
        return data
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _thumb(frame):
    return frame.reformat(width=THUMB_WIDTH, height=THUMB_HEIGHT, format="rgb24").to_ndarray()


def _difference(before, after):
    difference = np.abs(after.astype(np.int16) - before).mean(axis=2)
    # The regional signal preserves small changed numbers and coloured annotations.
    tiles = difference.reshape(THUMB_HEIGHT // 8, 8, THUMB_WIDTH // 8, 8)
    local = float(tiles.mean(axis=(1, 3)).max()) / 255
    overall = float(difference.mean()) / 255
    return overall, local


def _scan(video, notify, cancel_check):
    import av

    observations = []
    keyframes = []
    with av.open(str(video)) as container:
        stream = primary_video_stream(container)
        if stream is None:
            raise ValueError("所选文件不包含可用的视频轨道。")
        stream.thread_type = "AUTO"
        origin = playback_origin(container, stream)
        duration = (container.duration or 0) / 1_000_000
        next_sample = 0.0
        last_report = -10.0
        previous = None
        last_time = None
        for frame in container.decode(stream):
            _cancel(cancel_check)
            time = presentation_time(frame, origin)
            if time is None:
                continue
            last_time = time
            if frame.key_frame:
                keyframes.append(time)
            if time + 1e-9 < next_sample:
                continue
            next_sample = (math.floor((time + 1e-9) / SAMPLE_PERIOD) + 1) * SAMPLE_PERIOD
            signature = _thumb(frame)
            if previous is not None:
                overall, local = _difference(previous, signature)
                observations.append((time, overall, local))
            previous = signature
            if time - last_report >= 5:
                notify(0.65 * min(time / duration, 1) if duration else None, "正在检查画面变化…")
                last_report = time
    if last_time is None:
        raise ValueError("未找到可定位的画面。")
    return max(duration, last_time + 0.001), observations, keyframes


def _scene_times(observations, duration):
    if not observations:
        return [(0.0, 0.0)]
    scores = np.array([(overall, local) for _, overall, local in observations])
    medians = np.median(scores, axis=0)
    deviations = np.median(np.abs(scores - medians), axis=0)
    global_threshold = max(0.035, min(0.23, medians[0] + 5 * deviations[0]))
    local_threshold = max(0.075, min(0.70, medians[1] + 6 * deviations[1]))
    scenes = [(0.0, 0.0)]
    for time, overall, local in observations:
        if time >= duration:
            break
        if overall >= global_threshold or local >= local_threshold:
            score = max(overall / global_threshold, local / local_threshold)
            scenes.append((time, score))
    return scenes


def _candidate_intervals(scenes, duration):
    """Keep strong changes and fill sparse coverage instead of replacing detections."""
    max_changes = min(90, max(12, math.ceil(duration / 22)))
    ranked = sorted(scenes[1:], key=lambda item: (-item[1], item[0]))[:max_changes]
    chosen = dict([scenes[0], *ranked])
    points = sorted(chosen)
    for start, end in zip(points, [*points[1:], duration]):
        if end - start > FILL_PERIOD:
            intervals = math.ceil((end - start) / FILL_PERIOD)
            for step in range(1, intervals):
                chosen[start + (end - start) * step / intervals] = 0.0
    boundaries = sorted({*chosen, *(time for time, _ in scenes), duration})
    return [
        (time, boundaries[bisect_right(boundaries, time)], chosen[time])
        for time in sorted(chosen) if time < duration
    ]


def _ocr_engine(available):
    if not available:
        return None
    try:
        from rapidocr import RapidOCR

        # Bound detection cost while recognition still starts from the original image.
        return RapidOCR(params={
            "Global.log_level": "error",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "Det.limit_side_len": 1280,
            "Det.limit_type": "max",
        })
    except Exception:
        return None


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _terms(text):
    normalized = _normalized(text)
    tokens = set(LATIN_WORD.findall(normalized))
    for run in CJK.findall(normalized):
        if len(run) == 1:
            tokens.add(run)
        else:
            tokens.update(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def _references(segments, starts, start, end, text):
    nearby = segments[:bisect_left(starts, end)]
    overlapping = [segment for segment in nearby if segment["end"] > start]
    ocr_terms = _terms(text)
    spoken = _terms(" ".join(segment["text"] for segment in overlapping))
    if not overlapping:
        match = "unmatched"
    elif len(ocr_terms) >= 3 and len(spoken) >= 3:
        overlap = len(ocr_terms & spoken) / min(len(ocr_terms), len(spoken))
        match = "weak" if overlap < 0.10 else "matched"
    else:
        match = "time"
    return [segment["id"] for segment in overlapping], match


def _decode_candidates(container, stream, times, keyframes):
    """Decode continuously across nearby targets and seek over long unused ranges."""
    current = []
    for time in times:
        anchor_index = bisect_right(keyframes, time) - 1
        anchor = keyframes[anchor_index] if anchor_index >= 0 else 0.0
        if current and anchor - current[-1] >= 1.5:
            seek_before(container, stream, current[0])
            yield from frames_at_times(container, stream, current)
            current = []
        current.append(time)
    if current:
        seek_before(container, stream, current[0])
        yield from frames_at_times(container, stream, current)


def _capture_frames(video, intervals, keyframes, segments, stage, relative_dir, available, notify, cancel_check):
    import av

    frames = []
    starts = [segment["start"] for segment in segments]
    engine = _ocr_engine(available)
    failures = 0
    rotation = mov_rotation(video)
    previous_signature = None
    previous_text = ""
    with av.open(str(video)) as container:
        stream = primary_video_stream(container)
        if stream is None:
            raise ValueError("所选文件不包含可用的视频轨道。")
        stream.thread_type = "AUTO"
        requested = (start for start, _, _ in intervals)
        decoded_frames = _decode_candidates(container, stream, requested, keyframes)
        for i, (interval, decoded) in enumerate(zip(intervals, decoded_frames), 1):
            _cancel(cancel_check)
            start, end, strength = interval
            actual, frame = decoded
            signature = _thumb(frame)
            duplicate = False
            if previous_signature is not None:
                overall, local = _difference(previous_signature, signature)
                duplicate = overall < 0.006 and local < 0.025
            adjacent = frames and start <= frames[-1]["end"] + SAMPLE_PERIOD
            if duplicate and adjacent and start - frames[-1]["start"] < FILL_PERIOD / 2:
                last = frames[-1]
                last["end"] = end
                last["segment_ids"], last["match"] = _references(segments, starts, last["start"], end, last["ocr"])
            else:
                frame_id = f"F{i:05d}"
                name = f"{frame_id}.jpg"
                image = apply_rotation(frame.to_image(), rotation)
                image.thumbnail((1920, 1920))
                image.save(stage / name, quality=92)
                text = previous_text if duplicate else ""
                if engine and not duplicate:
                    try:
                        rgb = np.asarray(image.convert("RGB"))
                        result = engine(rgb[:, :, ::-1].copy())
                        text = "\n".join(result.txts or ())
                    except Exception:
                        failures += 1
                group = frames[-1]["visual_group"] if duplicate else frame_id
                ids, match = _references(segments, starts, start, end, text)
                frames.append({
                    "id": frame_id, "time": actual, "start": start, "end": end,
                    "path": f"{relative_dir}/{name}", "ocr": text, "segment_ids": ids,
                    "match": match, "scene_score": strength, "visual_group": group,
                })
                previous_signature, previous_text = signature, text
            notify(0.65 + 0.34 * i / len(intervals), "正在读取截图文字…" if engine else "正在保存关键帧…")
    status = ("partial" if failures else "ready") if engine else ("partial" if available else "unavailable")
    return frames, status


def _chapters(frames, duration):
    chapters = []
    start = 0.0
    while start < duration:
        end = min(start + CHAPTER_PERIOD, duration)
        midpoint = (start + end) / 2
        within = [frame for frame in frames if start <= frame["time"] < end]
        chosen = min(within or frames, key=lambda frame: (not bool(frame["ocr"]), abs(frame["time"] - midpoint)))
        chapters.append({"start": start, "end": end, "frame_id": chosen["id"]})
        start = end
    return chapters


def _visual_key(frame):
    return frame.get("visual_group", frame["path"])


def _recommended(frames, segments, ocr_status):
    by_group = {_visual_key(frame): frame for frame in frames}
    frequency = Counter(word for frame in by_group.values()
                        for word in {_normalized(line) for line in frame["ocr"].splitlines()})
    common = {line for line, count in frequency.items() if count >= max(3, len(by_group) / 4)}
    spoken = {segment["id"]: segment["text"] for segment in segments}
    ranked = []
    for frame in frames:
        lines = [line for line in frame["ocr"].splitlines() if _normalized(line) not in common]
        context = frame["ocr_context"] = "\n".join(lines)
        han_chars = sum(map(len, CJK.findall(context)))
        words = {word for word in LATIN_WORD.findall(context.casefold()) if word.isalpha() and len(word) >= 3}
        legible = han_chars >= 4 or len(words) >= 3
        described = any(cue in spoken[segment_id]
                        for segment_id in frame["segment_ids"] for cue in VISUAL_CUES)
        if legible or described or (ocr_status != "ready" and frame["scene_score"] >= 1.0):
            ranked.append((frame, legible, described))
    ranked.sort(key=lambda item: (not item[1], not item[2], -item[0]["scene_score"], item[0]["time"]))
    picked = []
    groups = set()
    for frame, _, _ in ranked:
        group = _visual_key(frame)
        if group in groups:
            continue
        picked.append(frame)
        groups.add(group)
        if len(picked) == 8:
            break
    return [frame["id"] for frame in sorted(picked, key=lambda frame: frame["time"])]


def _write_timeline(path, data):
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def publish_timeline_stage(staging_dir, output_dir, *, subtitle_directory=None):
    """Install staged evidence, publishing the timeline after its dependent files."""
    stage = Path(staging_dir)
    output = Path(output_dir).resolve()
    frame_folders = stage / "frames"
    moved_frames = []
    previous_subtitles = []
    try:
        if frame_folders.is_dir():
            frame_root = output / "frames"
            frame_root.mkdir(exist_ok=True)
            if not frame_root.resolve().is_relative_to(output):
                raise ValueError("课程截图目录必须位于课程输出目录内。")
            for folder in frame_folders.iterdir():
                target = frame_root / folder.name
                if target.exists():
                    raise FileExistsError(f"截图目录已存在：{target.name}")
                os.rename(folder, target)
                moved_frames.append(target)
        if subtitle_directory is not None:
            directory = Path(subtitle_directory).resolve()
            if not directory.is_relative_to(output):
                raise ValueError("课程字幕目录必须位于课程输出目录内。")
            directory.mkdir(parents=True, exist_ok=True)
            for name in ("course-subtitles.json", "transcript.srt"):
                source = stage / "subtitles" / name
                if not source.is_file():
                    continue
                target = directory / name
                backup = stage / f"previous-{name}" if target.is_file() else None
                if backup is not None:
                    shutil.copy2(target, backup)
                os.replace(source, target)
                previous_subtitles.append((target, backup))
        staged_timeline = stage / "timeline.json"
        if staged_timeline.is_file():
            os.replace(staged_timeline, output / "timeline.json")
    except (OSError, ValueError):
        for target, backup in reversed(previous_subtitles):
            if backup is None:
                target.unlink(missing_ok=True)
            else:
                os.replace(backup, target)
        for folder in moved_frames:
            shutil.rmtree(folder)
        raise


def prepare_course(video_path, segments, output_dir, *, source_stamp=None, source_ref=None, title=None,
                   progress_cb=None, cancel_check=None, staging_dir=None):
    """Build screenshot evidence, or reuse a validated cache before staging new files."""
    def notify(fraction, message):
        if progress_cb:
            progress_cb(fraction, message)

    _cancel(cancel_check)
    video = Path(video_path).resolve(strict=True)
    output = Path(output_dir).resolve()
    asset = source_identity(video)
    source = asset if source_stamp is None else source_stamp
    cues = _normalize_segments(segments)
    ocr_version = _ocr_version()
    key = _signature([TIMELINE_VERSION, source, cues, ocr_version])
    cached = load_cached_timeline(video, output, source_stamp=source_stamp)
    if cached and cached["cache_key"] == key and cached["ocr_status"] != "partial":
        notify(1, "已复用证据时间线。")
        return cached

    duration, observations, keyframes = _scan(video, notify, cancel_check)
    if cues and max(segment["end"] for segment in cues) > duration + 2:
        raise ValueError("文字时间范围超过视频时长，请核对音视频来源。")
    intervals = _candidate_intervals(_scene_times(observations, duration), duration)
    video_id = _signature(source)[:16]
    output.mkdir(parents=True, exist_ok=True)
    relative_dir = f"frames/{key[:12]}-{uuid4().hex[:8]}"
    staging = (tempfile.TemporaryDirectory(prefix=".timeline-", dir=output)
               if staging_dir is None else nullcontext(staging_dir))
    with staging as temporary:
        stage = Path(temporary)
        stage_frames = stage / relative_dir
        stage_frames.mkdir(parents=True)
        frames, ocr_status = _capture_frames(video, intervals, keyframes, cues, stage_frames, relative_dir,
                                             ocr_version, notify, cancel_check)
        _cancel(cancel_check)
        if not frames:
            raise ValueError("没有可供预览的关键帧。")
        if asset != source_identity(video):
            raise RuntimeError("视频在处理时发生变化，请重新准备证据。")
        data = {
            "version": TIMELINE_VERSION, "cache_key": key, "source_stamp": source,
            "asset_stamp": asset, "source": str(video), "media_kind": "video",
            "source_ref": list(source_ref) if source_ref else ["video", str(video)],
            "course_id": video_id, "title": title or video.stem,
            "duration": duration, "ocr_status": ocr_status, "segments": cues, "frames": frames,
            "chapters": _chapters(frames, duration),
            "recommended_frame_ids": _recommended(frames, cues, ocr_status),
        }
        _write_timeline(stage / "timeline.json", data)
        _cancel(cancel_check)
        if staging_dir is None:
            publish_timeline_stage(stage, output)
    notify(1, "视频证据已准备好。" if staging_dir is None else "正在核对视频证据…")
    return data


def prepare_text_course(media_path, segments, output_dir, *, duration=0, source_stamp=None,
                        source_ref=None, title=None, progress_cb=None, cancel_check=None, staging_dir=None):
    """Build timed text for audio and media without usable frames."""
    _cancel(cancel_check)
    media = Path(media_path).resolve(strict=True)
    asset = source_identity(media)
    source = asset if source_stamp is None else source_stamp
    cues = _normalize_segments(segments)
    if not cues:
        raise ValueError("没有可用于笔记的转录文字。")
    duration = float(duration or 0)
    if not math.isfinite(duration) or duration < 0:
        raise ValueError("音频时长无效。")
    duration = max(duration, max(cue["end"] for cue in cues))
    if not duration:
        raise ValueError("没有可定位的转录文字。")
    output = Path(output_dir).resolve()
    key = _signature([TIMELINE_VERSION, "audio", source, duration, cues])
    cached = load_cached_timeline(media, output, source_stamp=source_stamp)
    if cached and cached["cache_key"] == key:
        if progress_cb:
            progress_cb(1, "已复用文字证据。")
        return cached

    data = {
        "version": TIMELINE_VERSION, "cache_key": key, "source_stamp": source,
        "asset_stamp": asset, "source": str(media), "media_kind": "audio",
        "source_ref": list(source_ref) if source_ref else ["audio", str(media)],
        "course_id": _signature(source)[:16], "title": title or media.stem,
        "duration": duration, "ocr_status": "unavailable", "segments": cues, "frames": [],
        "chapters": [], "recommended_frame_ids": [],
    }
    output.mkdir(parents=True, exist_ok=True)
    staging = (tempfile.TemporaryDirectory(prefix=".timeline-", dir=output)
               if staging_dir is None else nullcontext(staging_dir))
    with staging as temporary:
        staged_timeline = Path(temporary) / "timeline.json"
        _write_timeline(staged_timeline, data)
        _cancel(cancel_check)
        if asset != source_identity(media):
            raise RuntimeError("媒体在处理时发生变化，请重新准备证据。")
        if staging_dir is None:
            publish_timeline_stage(temporary, output)
    if progress_cb:
        progress_cb(1, "文字证据已准备好。" if staging_dir is None else "正在核对文字证据…")
    return data


def search_evidence(timeline, query, limit=8):
    """Rank transcript and OCR hits by exact phrase first, then lexical overlap."""
    phrase = _normalized(query)
    if not phrase or limit <= 0:
        return []
    terms = _terms(phrase)
    frames = timeline["frames"]
    frame_times = [frame["time"] for frame in frames]
    hits = []
    shown_images = set()

    for kind, records in (("subtitle", timeline["segments"]), ("ocr", frames)):
        for record in records:
            text = record["text"] if kind == "subtitle" else record["ocr"]
            if not text:
                continue
            coverage = len(terms & _terms(text)) / len(terms) if terms else 0
            exact = phrase in _normalized(text)
            if not exact and coverage == 0:
                continue
            if kind == "ocr":
                key = _visual_key(record)
                if key in shown_images:
                    continue
                shown_images.add(key)
                start, frame_id = record["time"], record["id"]
            else:
                start = record["start"]
                index = bisect_right(frame_times, start) - 1
                frame_id = frames[max(0, index)]["id"] if frames else None
            hits.append({
                "course_id": timeline["course_id"], "id": record["id"], "kind": kind,
                "start": start, "end": record["end"], "text": text, "frame_id": frame_id,
                "score": round(coverage + (1 if exact else 0), 4),
            })
    hits.sort(key=lambda hit: (-hit["score"], hit["start"], hit["id"]))
    return hits[:limit]
