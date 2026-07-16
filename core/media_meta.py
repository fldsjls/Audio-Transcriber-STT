"""
Metadata y caratula de archivos LOCALES (audio/video), sin binarios externos.

- Duracion y frame de video con PyAV (ya es dependencia de faster-whisper).
- Caratula embebida con mutagen (MP3 APIC, MP4/M4A 'covr', FLAC pictures, OGG picture).
- Si un video no tiene caratula embebida, se toma un frame representativo con PyAV.

Todo es best-effort: cualquier fallo devuelve None en vez de romper.
"""
import os
from io import BytesIO

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv", ".m4v", ".mpg", ".mpeg"}


def _kind(path):
    ext = os.path.splitext(path)[1].lower()
    return "Video" if ext in VIDEO_EXTS else "Audio"


def _tag_title_artist(path):
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
        if f and f.tags:
            t = f.tags.get("title")
            a = f.tags.get("artist") or f.tags.get("albumartist")
            return (t[0] if t else None), (a[0] if a else None)
    except Exception:
        pass
    return None, None


def _cover_bytes(path):
    """Bytes de la primera imagen embebida, o None."""
    try:
        import mutagen
        f = mutagen.File(path)
        if f is None:
            return None
        # FLAC / objetos con .pictures
        pics = getattr(f, "pictures", None)
        if pics:
            return pics[0].data
        tags = getattr(f, "tags", None)
        if not tags:
            return None
        # MP3 ID3 -> APIC
        try:
            apics = tags.getall("APIC")
            if apics:
                return apics[0].data
        except Exception:
            pass
        # MP4 / M4A -> covr
        try:
            if "covr" in tags:
                covr = tags["covr"]
                if covr:
                    return bytes(covr[0])
        except Exception:
            pass
        # OGG / Vorbis -> METADATA_BLOCK_PICTURE (base64)
        for key in ("metadata_block_picture", "METADATA_BLOCK_PICTURE"):
            try:
                if key in tags:
                    import base64
                    from mutagen.flac import Picture
                    data = tags[key]
                    if isinstance(data, list):
                        data = data[0]
                    return Picture(base64.b64decode(data)).data
            except Exception:
                pass
    except Exception:
        return None
    return None


def _duration_seconds(path):
    try:
        import av
        with av.open(path) as c:
            if c.duration:
                return float(c.duration) / 1_000_000.0  # AV_TIME_BASE = 1e6
    except Exception:
        pass
    return 0


def _video_frame(path):
    """Devuelve un PIL.Image de un frame representativo (~15%) o None."""
    try:
        import av
        with av.open(path) as c:
            vstreams = c.streams.video
            if not vstreams:
                return None
            v = vstreams[0]
            dur = c.duration or 0
            if dur:
                try:
                    c.seek(int(dur * 0.15), any_frame=False)
                except Exception:
                    pass
            for frame in c.decode(v):
                return frame.to_image()  # PIL.Image
    except Exception:
        return None
    return None


def _cover_image(path, kind):
    cb = _cover_bytes(path)
    if cb:
        try:
            from PIL import Image
            return Image.open(BytesIO(cb)).convert("RGB")
        except Exception:
            pass
    if kind == "Video":
        return _video_frame(path)
    return None


def frame_at(path, seconds):
    """Devuelve un PIL.Image del frame de video en `seconds` (o None)."""
    try:
        import av
        with av.open(path) as c:
            vstreams = c.streams.video
            if not vstreams:
                return None
            v = vstreams[0]
            try:
                c.seek(max(0, int(seconds * 1_000_000)), any_frame=False)
            except Exception:
                pass
            for frame in c.decode(v):
                return frame.to_image()
    except Exception:
        return None
    return None


def probe_local(path):
    """
    Analiza un archivo local. Devuelve:
      {title, uploader, duration, cover(PIL.Image|None), kind, size_mb}
    """
    kind = _kind(path)
    title, artist = _tag_title_artist(path)
    try:
        size_mb = os.path.getsize(path) / (1024 * 1024)
    except OSError:
        size_mb = 0
    return {
        "title": title or os.path.basename(path),
        "uploader": artist,
        "duration": _duration_seconds(path),
        "cover": _cover_image(path, kind),
        "kind": kind,
        "size_mb": size_mb,
    }
