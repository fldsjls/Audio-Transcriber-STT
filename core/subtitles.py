"""Read timed text subtitles shared by local video workflows."""

import math
import re

from .video_frames import playback_origin, primary_video_stream


_LANGUAGE_CODES = {
    "spa": "es", "eng": "en", "por": "pt", "fra": "fr", "fre": "fr",
    "deu": "de", "ger": "de", "ita": "it", "jpn": "ja", "rus": "ru", "cat": "ca",
    "zho": "zh", "chi": "zh", "cmn": "zh", "yue": "zh",
}
_UNSPECIFIED_LANGUAGES = {"", "und", "mis", "mul"}
_DEFAULT_DISPOSITION = 1  # AV_DISPOSITION_DEFAULT
_ASS_OVERRIDE = re.compile(r"(?<!\\)\{\\[^{}]*\}")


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


def _language_code(tag):
    code = (tag or "").strip().lower().replace("_", "-").split("-", 1)[0]
    if code in _UNSPECIFIED_LANGUAGES:
        return None
    return _LANGUAGE_CODES.get(code, code)


def _text_tracks(container, language, prefer_language):
    tracks = []
    for stream in container.streams.subtitles:
        if not stream.codec_context or stream.codec_context.codec.bitmap_sub:
            continue
        track_language = _language_code(stream.metadata.get("language"))
        if language and not prefer_language and track_language not in (None, language):
            continue
        is_default = (getattr(stream, "disposition", 0) or 0) & _DEFAULT_DISPOSITION
        priority = (bool(language and track_language != language), not is_default, stream.index)
        tracks.append((priority, track_language))
    return [(priority[2], track_language) for priority, track_language in sorted(tracks)]


def _subtitle_text(rect):
    if rect.type == b"ass":
        # The same libavcodec dialogue layout is used by old and new PyAV.
        text = (rect.ass or b"").split(b",", 8)[-1].decode("utf-8", errors="replace")
        return (_ASS_OVERRIDE.sub("", text).replace(r"\N", "\n").replace(r"\n", "\n")
                .replace(r"\h", " ").replace(r"\{", "{").replace(r"\}", "}"))
    if rect.type == b"text":
        return (rect.text or b"").decode("utf-8", errors="replace")
    return ""


def _embedded_track_segments(container, stream, duration, cancel_check, *, probe_packets=None):
    origin = playback_origin(container, primary_video_stream(container) or stream)
    decode_set = getattr(stream.codec_context, "decode2", None)
    segments = []
    packets = container.demux() if probe_packets else container.demux(stream)
    for index, packet in enumerate(packets):
        if cancel_check and cancel_check():
            raise InterruptedError()
        if probe_packets and index >= probe_packets:
            break
        if packet.stream.index != stream.index:
            continue
        time_base = packet.time_base or stream.time_base
        if not packet.size or packet.pts is None or not time_base:
            continue
        packet_time = float(packet.pts * time_base) - origin
        # Older PyAV exposes timed SubtitleSet objects through Packet.decode().
        subtitles = (decode_set(packet),) if decode_set else packet.decode()
        for subtitle in subtitles:
            if subtitle is None:
                continue
            start = max(0.0, packet_time + subtitle.start_display_time / 1000)
            end = (packet_time + subtitle.end_display_time / 1000
                   if subtitle.start_display_time < subtitle.end_display_time < 0xFFFFFFFF
                   else packet_time + float((packet.duration or 0) * time_base))
            if duration:
                end = min(end, duration)
            text = "\n".join(filter(None, (_subtitle_text(rect).strip() for rect in subtitle)))
            if start < end and text:
                segments.append({"start": start, "end": end, "text": text})
                if probe_packets:
                    return validate_segments(segments, duration)
    return validate_segments(sorted(segments, key=lambda cue: cue["start"]), duration)


def read_embedded_transcript(path, *, language=None, duration=0, cancel_check=None, prefer_language=False,
                             probe_packets=None):
    """Read timed text from a local container, returning None without a usable track.

    A requested language accepts matching or unlabeled tracks. With
    prefer_language enabled, it can also fall back to other languages.
    """
    import av

    if cancel_check and cancel_check():
        raise InterruptedError()
    try:
        with av.open(str(path)) as container:
            tracks = _text_tracks(container, _language_code(language), prefer_language)
            duration = duration or (container.duration or 0) / 1_000_000
            has_audio = bool(container.streams.audio)
    except InterruptedError:
        raise
    except av.error.FFmpegError:
        return None
    for index, track_language in tracks:
        try:
            with av.open(str(path)) as container:
                segments = _embedded_track_segments(container, container.streams[index], duration, cancel_check,
                                                     probe_packets=probe_packets)
        except InterruptedError:
            raise
        except (av.error.FFmpegError, ValueError):
            # A malformed or empty track should not hide the next usable one.
            continue
        return {
            "segments": segments,
            "text": " ".join(cue["text"] for cue in segments),
            "language": track_language,
            "duration": duration or max(cue["end"] for cue in segments),
            "has_audio": has_audio,
        }
    return None
