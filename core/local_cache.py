"""Discover reusable local transcription history and note evidence."""

from dataclasses import dataclass
import json
import os
from pathlib import Path

from . import history
from .course.input import course_directory, load_subtitles, source_identity
from .course.timeline import load_cached_timeline
from .subtitles import validate_segments


@dataclass(frozen=True, slots=True)
class LocalCache:
    source_stamp: dict
    history_id: str | None = None
    has_evidence: bool = False
    has_subtitles: bool = False
    has_text: bool = False


@dataclass(frozen=True, slots=True)
class LocalCachePreview:
    cache: LocalCache | None = None
    history_job: dict | None = None
    note_segments: list[dict] | None = None
    note_kind: str | None = None
    note_duration: float | None = None


def _check_cancel(cancel_check):
    if cancel_check is not None and cancel_check():
        raise InterruptedError()


def _source_stamp(path):
    try:
        return source_identity(path)
    except (OSError, ValueError, RuntimeError):
        return None


def _stamp_key(stamp):
    if not isinstance(stamp, dict):
        return None
    path, size, modified = stamp.get("path"), stamp.get("size"), stamp.get("mtime_ns")
    if not isinstance(path, str) or not os.path.isabs(path) or type(size) is not int or type(modified) is not int:
        return None
    return os.path.normcase(os.path.normpath(path)), size, modified


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _read_text(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def _checked_segments(segments, duration=0):
    if not isinstance(segments, list):
        return None
    try:
        return validate_segments(segments, duration)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def _history_payload(folder, metadata, segments):
    cover = folder / "cover.png"
    return {
        "meta": metadata,
        "segments": segments,
        "original_segments": _checked_segments(_read_json(folder / "original-segments.json")),
        "text": _read_text(folder / "transcript.txt") or "\n".join(segment["text"] for segment in segments),
        "summary_md": _read_text(folder / "summary.md") or None,
        "cover_path": str(cover) if cover.is_file() else None,
    }


def _history_source_matches(metadata, stamp_key):
    reference = metadata.get("source_ref")
    path = metadata.get("source")
    if reference is not None:
        if (not isinstance(reference, (tuple, list)) or len(reference) != 2
                or reference[0] not in ("audio", "video") or not reference[1]):
            return False
        path = reference[1]
    return path is None or (isinstance(path, str) and _stamp_key(_source_stamp(path)) == stamp_key)


def _history_matches(stamps, *, include_preview, cancel_check):
    wanted = {_stamp_key(stamp) for stamp in stamps}
    if not wanted:
        return {}
    _check_cancel(cancel_check)
    try:
        entries = history.list_jobs()
        root = Path(history.job_dir("")).resolve()
    except (OSError, ValueError, RuntimeError):
        return {}
    if not isinstance(entries, list):
        return {}

    matches, visited = {}, set()
    for entry in entries:
        _check_cancel(cancel_check)
        job_id = entry.get("id") if isinstance(entry, dict) else None
        if (not isinstance(job_id, str) or not job_id or job_id in (".", "..")
                or any(char in job_id for char in "/\\:") or job_id in visited):
            continue
        visited.add(job_id)
        try:
            folder = Path(history.job_dir(job_id)).resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        if folder == root or not folder.is_relative_to(root):
            continue
        metadata = _read_json(folder / "meta.json")
        key = _stamp_key(metadata.get("source_stamp")) if isinstance(metadata, dict) else None
        if key not in wanted or not _history_source_matches(metadata, key):
            continue
        title = metadata.get("title")
        if title is not None and not isinstance(title, str):
            continue
        segments = _checked_segments(_read_json(folder / "segments.json"), metadata.get("duration") or 0)
        if not segments:
            continue
        matches[key] = (job_id, _history_payload(folder, metadata, segments) if include_preview else None)
        wanted.remove(key)
        if not wanted:
            break
    return matches


def _note_cache(path, stamp, output_dir):
    try:
        directory = course_directory(output_dir, path)
    except (OSError, ValueError, RuntimeError):
        return None, None
    try:
        timeline = load_cached_timeline(path, directory)
    except (RuntimeError, AttributeError, IndexError, OverflowError):
        timeline = None
    try:
        subtitles = load_subtitles(directory, stamp)
    except (OverflowError, RecursionError):
        subtitles = None
    return timeline, subtitles


def _scan_local_caches(paths, output_dir, *, include_preview, cancel_check):
    stamps = {}
    for source in paths:
        _check_cancel(cancel_check)
        path = str(source)
        if path not in stamps and (stamp := _source_stamp(path)) is not None:
            stamps[path] = stamp

    history_matches = _history_matches(stamps.values(), include_preview=include_preview, cancel_check=cancel_check)
    results = {}
    for path, stamp in stamps.items():
        _check_cancel(cancel_check)
        history_id, history_job = history_matches.get(_stamp_key(stamp), (None, None))
        timeline, subtitles = _note_cache(path, stamp, output_dir)
        timeline_text = _checked_segments(timeline["segments"]) if timeline else None
        # A valid video timeline may contain only screenshots.
        if timeline and timeline["segments"] and not timeline_text:
            timeline = None
        _check_cancel(cancel_check)
        if _source_stamp(path) != stamp:
            continue
        note_text = timeline_text or subtitles
        cache = LocalCache(stamp, history_id, timeline is not None, bool(subtitles), bool(note_text))
        if not include_preview or history_job is not None or not note_text:
            results[path] = LocalCachePreview(cache, history_job)
            continue
        note_kind, note_duration = None, None
        if timeline:
            ref = timeline.get("source_ref")
            note_kind = (ref[0] if isinstance(ref, (list, tuple)) and ref and ref[0] in ("audio", "video")
                         else timeline.get("media_kind", "video"))
            note_duration = timeline["duration"]
        results[path] = LocalCachePreview(cache, note_segments=note_text,
                                          note_kind=note_kind, note_duration=note_duration)
    return results


def inspect_local_caches(paths, output_dir, *, cancel_check=None) -> dict[str, LocalCache]:
    """Return the cache indicators after one scan of the local history index."""
    matches = _scan_local_caches(paths, output_dir, include_preview=False, cancel_check=cancel_check)
    return {path: preview.cache for path, preview in matches.items() if preview.cache is not None}


def load_local_cache_preview(path, output_dir, *, cancel_check=None) -> LocalCachePreview:
    """Recheck the selected file and load only its preferred reusable result."""
    path = str(path)
    matches = _scan_local_caches((path,), output_dir, include_preview=True, cancel_check=cancel_check)
    return matches.get(path, LocalCachePreview())
