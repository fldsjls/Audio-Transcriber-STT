"""Source identity and subtitle I/O for a local course."""

import hashlib
import json
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from core.exporters import save_srt


_STAMP = r"(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})"
_TIMING = re.compile(rf"{_STAMP}\s+-->\s+{_STAMP}(?:\s+.*)?")


def source_identity(path):
    path = Path(path).resolve(strict=True)
    stat = path.stat()
    if not path.is_file() or path.suffix.lower() != ".mp4":
        raise ValueError("请选择本地 MP4 视频。")
    return {"path": os.path.normcase(str(path)), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def course_directory(output_root, path):
    source = source_identity(path)
    name = re.sub(r"[^\w-]+", "-", Path(path).stem).strip("-")[:48] or "course"
    suffix = hashlib.sha256(source["path"].encode("utf-8")).hexdigest()[:12]
    return Path(output_root) / "courses" / f"{name}-{suffix}"


def _seconds(fields):
    hour, minute, second, millis = map(int, fields)
    return hour * 3600 + minute * 60 + second + millis / 1000


def validate_segments(segments, duration=0):
    """Allow overlapping cues, keeping their original order and timing."""
    checked = []
    previous = -1.0
    for index, segment in enumerate(segments, 1):
        start, end = float(segment["start"]), float(segment["end"])
        body = segment["text"].strip()
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end and body):
            raise ValueError(f"第 {index} 条字幕的时间或文字无效。")
        if start < previous:
            raise ValueError(f"第 {index} 条字幕的时间早于前一条。")
        if duration and end > duration + 0.5:
            raise ValueError(f"第 {index} 条字幕超出视频时长，请核对字幕和视频是否对应。")
        checked.append({"start": start, "end": end, "text": body})
        previous = start
    if not checked:
        raise ValueError("未找到可用字幕。")
    return checked


def read_srt(path, duration=0):
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    segments = []
    for index, block in enumerate(re.split(r"\n\s*\n", text), 1):
        lines = block.splitlines()
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        timing = _TIMING.fullmatch(lines[0].strip()) if lines else None
        if not timing:
            raise ValueError(f"第 {index} 段 SRT 的时间格式无效。")
        fields = timing.groups()
        segments.append({"start": _seconds(fields[:4]), "end": _seconds(fields[4:]),
                         "text": "\n".join(lines[1:])})
    return validate_segments(segments, duration)


def load_subtitles(directory, identity, duration=0):
    try:
        data = json.loads((Path(directory) / "course-subtitles.json").read_text(encoding="utf-8"))
        if data["source"] == identity:
            return validate_segments(data["segments"], duration)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


def save_subtitles(directory, identity, segments):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as out:
        temporary = Path(out.name)
    try:
        temporary.write_text(json.dumps({"source": identity, "segments": segments},
                                        ensure_ascii=False), encoding="utf-8")
        temporary.replace(directory / "course-subtitles.json")
        rounded = [{**cue, "start": round(cue["start"], 3), "end": round(cue["end"], 3)}
                   for cue in segments]
        save_srt(temporary, rounded)
        temporary.replace(directory / "transcript.srt")
    finally:
        temporary.unlink(missing_ok=True)
