"""Bounded local media inspection for the source list."""

from collections import OrderedDict
from itertools import islice
from pathlib import Path

from .subtitles import read_embedded_transcript
from .video_frames import playback_origin, presentation_time, primary_video_stream, seek_before


_OCR_CACHE = OrderedDict()


def _check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise InterruptedError()


def media_stamp(path):
    path = Path(path).resolve(strict=True)
    stamp = path.stat()
    return str(path), stamp.st_size, stamp.st_mtime_ns


def probe_media(path, *, cancel_check=None, inspect_subtitles=True):
    """Identify decodable tracks and, optionally, a usable sampled text cue."""
    import av

    _check_cancel(cancel_check)
    with av.open(str(path)) as media:
        video = primary_video_stream(media)
        streams = ([video] if video is not None else []) + list(media.streams.audio)
        duration = float(media.duration or 0) / 1_000_000
        if not duration:
            duration = max((float(s.duration * s.time_base) for s in streams
                            if s.duration is not None and s.time_base), default=0.0)
        expected = {s.type for s in streams}
        decoded = set()
        if streams:
            for packet in islice(media.demux(*streams), 256):
                _check_cancel(cancel_check)
                kind = packet.stream.type
                if kind in decoded:
                    continue
                try:
                    if packet.decode():
                        decoded.add(kind)
                except (av.error.FFmpegError, ValueError):
                    continue
                if decoded == expected:
                    break
        if not decoded:
            raise ValueError("找不到可解码的音频或视频轨。")
        has_subtitle_streams = bool(media.streams.subtitles)

    embedded = bool(inspect_subtitles and has_subtitle_streams and read_embedded_transcript(
        path, duration=duration, cancel_check=cancel_check, probe_packets=4096,
    ))
    return {"kind": "Video" if "video" in decoded else "Audio", "duration": duration,
            "has_video": "video" in decoded, "has_audio": "audio" in decoded,
            "has_subtitle_tracks": has_subtitle_streams, "embedded_subtitles": embedded}


def _caption_candidates(result, width, height):
    candidates = []
    if result.boxes is None or result.txts is None or result.scores is None:
        return candidates
    for box, text, score in zip(result.boxes, result.txts, result.scores):
        left, right = min(point[0] for point in box), max(point[0] for point in box)
        y = sum(point[1] for point in box) / (len(box) * height)
        x = (left + right) / (2 * width)
        normalized = "".join(char for char in text.casefold() if char.isalnum())
        if (score >= 0.75 and len(normalized) >= 4 and right - left >= width * 0.09
                and 0.28 <= x <= 0.72 and 0.62 <= y <= 0.96):
            candidates.append((y, normalized))
    return candidates


def likely_caption_band(samples):
    """Require three samples in one band and a change in its non-static text."""
    for y, _ in (candidate for sample in samples for candidate in sample):
        lines = [frozenset(text for position, text in sample if abs(position - y) <= 0.045)
                 for sample in samples]
        hits = [line for line in lines if line]
        if len(hits) < 3:
            continue
        static = frozenset.intersection(*hits)
        changing = [line - static for line in hits if line - static]
        if len(changing) >= 3 and len(set(changing)) >= 2:
            return True
    return False


def _sample_frame(media, stream, target, cancel_check):
    seek_before(media, stream, target)
    origin = playback_origin(media, stream)
    previous = None
    for packet in islice(media.demux(stream), 512):
        _check_cancel(cancel_check)
        for frame in packet.decode():
            seconds = presentation_time(frame, origin)
            if seconds is not None:
                if seconds >= target:
                    return previous or (seconds, frame)
                previous = seconds, frame
    return previous


def hard_subtitle_status(path, duration, *, cancel_check=None):
    """Sample at most six reduced video frames with the optional local OCR."""
    import av
    import numpy as np
    from .course.timeline import _ocr_engine, _ocr_version

    _check_cancel(cancel_check)
    version = _ocr_version()
    if not version or duration <= 0:
        return "unavailable"
    stamp = media_stamp(path)
    key = (stamp, version)
    if key in _OCR_CACHE:
        _OCR_CACHE.move_to_end(key)
        return _OCR_CACHE[key]
    engine = _ocr_engine(version)
    if engine is None:
        return "unavailable"

    samples, timestamps = [], set()
    with av.open(str(path)) as media:
        stream = primary_video_stream(media)
        if stream is None:
            return "unavailable"
        for index in range(1, 7):
            _check_cancel(cancel_check)
            try:
                matched = _sample_frame(media, stream, duration * index / 7, cancel_check)
            except (av.error.FFmpegError, ValueError):
                continue
            if matched is None or round(matched[0], 3) in timestamps:
                continue
            seconds, frame = matched
            timestamps.add(round(seconds, 3))
            image = frame.to_image()
            image.thumbnail((960, 720))
            result = engine(np.asarray(image))
            samples.append(_caption_candidates(result, *image.size))

    _check_cancel(cancel_check)
    if media_stamp(path) != stamp:
        raise InterruptedError()
    status = "hard" if likely_caption_band(samples) else "not_detected" if samples else "unavailable"
    _OCR_CACHE[key] = status
    if len(_OCR_CACHE) > 64:
        _OCR_CACHE.popitem(last=False)
    return status
