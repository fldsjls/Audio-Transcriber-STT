"""Choose and cache the media tracks needed to prepare notes for a network link."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import islice
import math
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

import av
import yt_dlp

from .downloader import fetch_info


_AUDIO_EXTENSIONS = {"aac", "ac3", "flac", "m4a", "mp3", "oga", "ogg", "opus", "wav", "wma"}
_VIDEO_CONTAINERS = {"avi", "flv", "m4v", "mkv", "mov", "mp4", "mpeg", "mpg", "ts", "webm", "wmv"}


@dataclass(frozen=True)
class DownloadSettings:
    mode: str = "video"
    max_resolution: int = 720
    codec: str = "auto"
    audio_track: str | None = None


@dataclass(frozen=True)
class AudioTrack:
    id: str
    label: str


@dataclass(frozen=True)
class _Format:
    id: str
    resolution: int | None
    codec: str | None
    has_video: bool
    has_audio: bool
    size: int | None
    audio_track: AudioTrack | None
    audio_preference: float


@dataclass(frozen=True)
class FormatCatalog:
    source_key: str
    formats: tuple[_Format, ...]
    resolutions: tuple[int, ...]
    audio_tracks: tuple[AudioTrack, ...]


@dataclass(frozen=True)
class DownloadPlan:
    video_id: str | None
    audio_id: str | None
    resolution: int | None
    codec: str | None
    estimated_size: int | None
    warnings: tuple[str, ...]
    audio_track: str | None = None


@dataclass(frozen=True)
class NetworkMedia:
    source_key: str
    video_path: Path | None
    audio_path: Path | None
    video_id: str | None
    audio_id: str | None
    warnings: tuple[str, ...]
    resolution: int | None = None
    codec: str | None = None
    audio_track: str | None = None


def _hash(value):
    return sha256(value.encode("utf-8")).hexdigest()[:24]


def network_source_key(metadata, url=""):
    """Keep rendition selection out of the identity of the original media."""
    metadata = metadata or {}
    raw = metadata.get("raw") or metadata
    provider = str(raw.get("extractor_key") or raw.get("extractor") or "").lower()
    media_id = str(raw.get("id") or "")
    address = raw.get("webpage_url") or metadata.get("webpage_url") or url
    if provider and provider != "generic" and media_id:
        if provider == "bilibili" and not re.search(r"_p\d+$", media_id):
            part = parse_qs(urlsplit(address).query).get("p", [""])[0]
            media_id = f"{media_id}_p{int(part) if part.isdecimal() else 1}"
        return f"{provider}:{media_id}"
    return f"url:{_hash(address.split('#', 1)[0])}" if address else ""


def _positive_int(value):
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result > 0 else None


def _codec(value):
    value = str(value or "").lower()
    if value.startswith(("avc", "h264")):
        return "h264"
    if value.startswith(("hevc", "h265", "hev1", "hvc1")):
        return "hevc"
    if value.startswith(("av01", "av1")):
        return "av1"
    return value.split(".", 1)[0] if value and value != "none" else None


def _track(raw):
    track = raw.get("audio_track")
    fields = track if isinstance(track, dict) else {}
    explicit = raw.get("audio_track_id") or fields.get("id")
    language = str(raw.get("language") or fields.get("language") or "").strip()
    if language.lower() in {"und", "unknown", "none"}:
        language = ""
    role = str(raw.get("audio_role") or fields.get("role") or "").strip()
    note = str(raw.get("format_note") or "").lower()
    if not role:
        if "descriptive" in note or "audio description" in note:
            role = "解说"
        elif "dubbed" in note or "auto-dubbed" in note:
            role = "配音"
    name = str(raw.get("audio_track_name") or fields.get("title") or fields.get("name") or "").strip()
    if isinstance(track, str):
        name = name or track.strip()
    if not (explicit or language or role or name):
        return None
    key = str(explicit) if explicit else "|".join(part.casefold() for part in (language, role, name))
    label = name or " · ".join(part for part in (language, role) if part) or str(explicit)
    return AudioTrack(key, label)


def _preference(raw):
    try:
        value = float(raw.get("language_preference") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return value if math.isfinite(value) else 0


def format_catalog(metadata):
    """Build displayable options from yt-dlp metadata without downloading media."""
    metadata = metadata or {}
    raw = metadata.get("raw") or metadata
    formats = []
    for item in raw.get("formats") or ((raw,) if raw.get("format_id") else ()):
        if not isinstance(item, dict) or item.get("has_drm") is True or item.get("format_id") is None:
            continue
        height, width = _positive_int(item.get("height")), _positive_int(item.get("width"))
        resolution = min(height, width) if height and width else height
        codec = _codec(item.get("vcodec"))
        has_video = item.get("vcodec") != "none" and bool(codec or height or width)
        has_audio = bool(item.get("acodec") and item["acodec"] != "none")
        extension = str(item.get("ext") or "").lower()
        if not item.get("acodec"):
            has_audio = extension in _AUDIO_EXTENSIONS or extension in _VIDEO_CONTAINERS
        if not item.get("vcodec") and extension in _VIDEO_CONTAINERS:
            has_video = True
        if has_video or has_audio:
            size = _positive_int(item.get("filesize")) or _positive_int(item.get("filesize_approx"))
            formats.append(_Format(str(item["format_id"]), resolution, codec, has_video, has_audio,
                                   size, _track(item) if has_audio else None, _preference(item)))
    resolutions = sorted({item.resolution for item in formats if item.has_video and item.resolution}, reverse=True)
    tracks = {item.audio_track.id: item.audio_track for item in formats if item.audio_track}
    return FormatCatalog(network_source_key(metadata), tuple(formats), tuple(resolutions),
                         tuple(tracks.values()) if len(tracks) > 1 else ())


def _audio_candidates(formats, settings):
    return [item for item in formats if item.has_audio and (
        not item.has_video or settings.mode == "audio"
        or item.resolution is None or item.resolution <= settings.max_resolution
    )]


def _same_audio(item, track):
    return (item.audio_track.id if item.audio_track else None) == track


def _best_audio(items):
    return max(reversed(items), key=lambda item: (item.audio_preference, not item.has_video), default=None)


def plan_download(catalog, settings):
    """Resolve the best actual tracks while respecting the picture resolution cap."""
    audio_candidates = _audio_candidates(catalog.formats, settings)
    matching_audio = [item for item in audio_candidates if _same_audio(item, settings.audio_track)]
    warnings = []
    if settings.audio_track and not matching_audio:
        warnings.append("所选音轨不可用，将使用来源默认音轨。")
    audio = _best_audio(matching_audio if settings.audio_track and matching_audio else audio_candidates)
    preferred_audio = audio.audio_track.id if audio and audio.audio_track else None
    videos = [item for item in catalog.formats if item.has_video and item.resolution
              and item.resolution <= settings.max_resolution]
    video = None
    if settings.mode == "video":
        video = max(reversed(videos), key=lambda item: (
            item.resolution, item.codec == settings.codec, item.has_audio and _same_audio(item, preferred_audio),
        ), default=None)
        if video is None:
            warnings.append("找不到符合所选画质上限的视频，将尝试使用音频。")
        elif settings.codec != "auto" and video.codec != settings.codec:
            warnings.append("所选画质下的偏好编码不可用，将使用可用编码。")
    if video and video.has_audio and _same_audio(video, preferred_audio):
        audio = video
    elif not video and audio and audio.has_video:
        warnings.append("来源没有合适的独立音轨，将从合流素材读取音频。")
    streams = {item.id: item for item in (video, audio) if item}
    size = sum(item.size for item in streams.values()) if streams and all(item.size for item in streams.values()) else None
    return DownloadPlan(video.id if video else None, audio.id if audio else None,
                        video.resolution if video else None, video.codec if video else None,
                        size, tuple(warnings), audio.audio_track.id if audio and audio.audio_track else None)


@dataclass(frozen=True)
class _DecodedMedia:
    resolution: int | None
    has_audio: bool
    codec: str | None = None


def _check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise InterruptedError()


def _decode_sample(path, cancel_check):
    """Validate real audio or video frames before a rendition can be reused."""
    resolution, codec, has_audio = None, None, False
    with av.open(str(path)) as container:
        video = tuple(stream for stream in container.streams.video
                      if not ((getattr(stream, "disposition", 0) or 0) & 1024))
        audio = tuple(container.streams.audio)
        if not video and not audio:
            return _DecodedMedia(None, False)
        for packet in islice(container.demux(*video, *audio), 512):
            _check_cancel(cancel_check)
            if (packet.stream.type == "video" and resolution) or (packet.stream.type == "audio" and has_audio):
                continue
            try:
                for frame in packet.decode():
                    if isinstance(frame, av.VideoFrame) and frame.width and frame.height:
                        resolution = min(frame.width, frame.height)
                        codec = _codec(packet.stream.codec_context.name)
                    elif isinstance(frame, av.AudioFrame) and frame.samples:
                        has_audio = True
            except av.error.FFmpegError:
                continue
            if (resolution or not video) and (has_audio or not audio):
                break
    return _DecodedMedia(resolution, has_audio, codec)


def _pick_download_path(staging, candidates):
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).resolve()
        if (path.is_relative_to(staging) and path.is_file() and path.name.startswith("media.")
                and not path.name.endswith((".part", ".ytdl"))):
            return path
    raise RuntimeError("下载未产生可用的本地媒体文件。")


def _download_rendition(url, source_key, format_id, staging, progress_cb, cancel_check):
    finished = []

    def on_progress(info):
        _check_cancel(cancel_check)
        if info.get("status") == "downloading":
            total = info.get("total_bytes") or info.get("total_bytes_estimate")
            progress_cb(min(1, (info.get("downloaded_bytes") or 0) / total) if total else None)
        elif info.get("status") == "finished":
            finished.append(info.get("filename"))

    def select_format(context):
        return (item for item in context.get("formats", ()) if str(item.get("format_id")) == format_id)

    options = {"format": select_format, "outtmpl": str(staging / "media.%(ext)s"), "noplaylist": True,
               "playlistend": 1, "quiet": True, "no_warnings": True, "noprogress": True, "socket_timeout": 10,
               "progress_hooks": [on_progress]}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            entries = info.get("entries") if info else None
            if entries:
                info = next(iter(entries), None)
            if not info or network_source_key(info, url) != source_key:
                raise RuntimeError("下载返回的来源或分 P 已变化，请重新加载链接。")
            downloads = info.get("requested_downloads") or ()
            candidates = [item.get("filepath") for item in downloads if item.get("format_id") == format_id]
            candidates.extend((info.get("filepath"), *reversed(finished), ydl.prepare_filename(info)))
    except yt_dlp.utils.DownloadError as exc:
        _check_cancel(cancel_check)
        raise RuntimeError("网络媒体轨道下载失败。") from exc
    _check_cancel(cancel_check)
    return _pick_download_path(staging, candidates)


def _verified_rendition(url, source_key, item, output_dir, *, video_limit=None, require_audio=False,
                       progress_cb, cancel_check):
    _check_cancel(cancel_check)
    target_dir = output_dir / _hash(source_key) / _hash(item.id)
    target_dir.mkdir(parents=True, exist_ok=True)

    def validate(path):
        actual = _decode_sample(path, cancel_check)
        if video_limit and (not actual.resolution or actual.resolution > video_limit):
            raise ValueError("画面无法解码或清晰度超出上限。")
        if require_audio and not actual.has_audio:
            raise ValueError("声音无法解码。")
        return actual

    for cached in target_dir.glob("media.*"):
        if not cached.is_file() or cached.is_symlink() or cached.name.endswith((".part", ".ytdl")):
            continue
        try:
            return cached, validate(cached)
        except (av.error.FFmpegError, ValueError):
            continue
    with TemporaryDirectory(prefix="media-", dir=target_dir) as temporary:
        downloaded = _download_rendition(url, source_key, item.id, Path(temporary), progress_cb, cancel_check)
        actual = validate(downloaded)
        _check_cancel(cancel_check)
        target = target_dir / downloaded.name
        os.replace(downloaded, target)
        return target, actual


def prepare_network_media(url, metadata, settings, output_dir, *, progress_cb=None, cancel_check=None):
    """Download validated native renditions without a video/audio merge step."""
    _check_cancel(cancel_check)
    if not metadata:
        metadata = fetch_info(url)
    _check_cancel(cancel_check)
    catalog = format_catalog(metadata)
    source_key = catalog.source_key or network_source_key(metadata or {}, url)
    plan = plan_download(catalog, settings)
    formats = {item.id: item for item in catalog.formats}
    warnings = list(plan.warnings)
    video_path = audio_path = None
    video = formats.get(plan.video_id)
    audio = formats.get(plan.audio_id)
    actual_video = None
    failed = set()

    def report(fraction, message):
        if progress_cb:
            progress_cb(fraction, message)

    def obtain(item, *, video_track):
        start = 0.0 if video_track or not video_path else 0.5
        span = 0.5 if video_track and audio and audio != video else 1.0 - start
        label = "正在下载视频轨…" if video_track else "正在下载音轨…"
        return _verified_rendition(url, source_key, item, Path(output_dir).resolve(),
                                   video_limit=settings.max_resolution if video_track else None,
                                   require_audio=not video_track, cancel_check=cancel_check,
                                   progress_cb=lambda part: report(None if part is None else start + span * part, label))

    if video:
        try:
            video_path, actual_video = obtain(video, video_track=True)
            if (not audio or audio == video) and actual_video.has_audio:
                audio_path, audio = video_path, video
        except InterruptedError:
            raise
        except (av.error.FFmpegError, OSError, RuntimeError, ValueError):
            failed.add(video.id)
            warnings.append("视频轨获取失败，将尝试使用音频。")
            video = None
    if audio and not audio_path:
        if video_path and audio == video:
            failed.add(audio.id)
        available = [item for item in _audio_candidates(catalog.formats, settings) if item.id not in failed]
        if audio.id not in failed:
            candidates = [audio]
        else:
            candidates = []
        same_track = [item for item in available if item.id != audio.id and _same_audio(item, plan.audio_track)]
        best_match = _best_audio(same_track)
        if best_match:
            candidates.append(best_match)
        default_audio = _best_audio([item for item in available if item not in candidates and item.id != audio.id])
        if default_audio:
            candidates.append(default_audio)
        for candidate in candidates:
            try:
                audio_path, _ = obtain(candidate, video_track=False)
                if candidate != audio:
                    warnings.append("原选音轨无法读取，已使用可用音轨。")
                audio = candidate
                break
            except InterruptedError:
                raise
            except (av.error.FFmpegError, OSError, RuntimeError, ValueError):
                continue
        if not audio_path:
            warnings.append("音轨获取失败。")
    if not video_path and not audio_path:
        raise RuntimeError(" ".join((*warnings, "没有取得可用于笔记的画面或音频。")))
    _check_cancel(cancel_check)
    report(1.0, "网络素材已准备。")
    return NetworkMedia(source_key, video_path, audio_path, video.id if video_path else None,
                        audio.id if audio_path else None, tuple(warnings),
                        actual_video.resolution if actual_video else None,
                        actual_video.codec if actual_video else None,
                        audio.audio_track.id if audio_path and audio.audio_track else None)
