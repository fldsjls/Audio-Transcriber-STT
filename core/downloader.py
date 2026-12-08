"""
Descarga y extraccion de metadata via yt-dlp (YouTube y +1000 sitios).

- fetch_info(url): metadata para el preview (titulo, autor, descripcion, thumbnail,
  duracion, plataforma) sin descargar.
- download_audio(url, out_dir, progress_cb): descarga el mejor audio disponible y
  devuelve la ruta del archivo. Se decodifica despues con PyAV (sin necesitar
  ffmpeg externo).

Patron reutilizado de Youtube-Video-MP3-Downlaoder/youtube_downloader.py
(fetch_info, load_thumbnail, progress_hook).
"""
import os
import re
from hashlib import sha256
from io import BytesIO

import yt_dlp

from .ffmpeg_utils import get_ffmpeg_dir
from .sources import detect_platform

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _clean(s):
    return _ANSI_RE.sub("", s or "").strip()


def fetch_info(url):
    """
    Extrae metadata sin descargar. Devuelve un dict normalizado:
      {title, uploader, description, thumbnail, duration, webpage_url, platform, raw}
    Lanza excepcion si la URL no es valida / no se puede resolver.
    """
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "playlistend": 1,
        "extract_flat": False,
    }
    ffdir = get_ffmpeg_dir()
    if ffdir:
        ydl_opts["ffmpeg_location"] = ffdir

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    # Si es playlist y llega con 'entries', tomamos el primer video.
    if info and info.get("entries") is not None:
        info = next(iter(info["entries"]), None)
    if not info:
        raise ValueError("链接没有可用的媒体条目。")

    return {
        "title": info.get("title") or "未命名",
        "uploader": info.get("uploader") or info.get("channel") or info.get("uploader_id") or "未知作者",
        "description": info.get("description") or "",
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration") or 0,
        "webpage_url": info.get("webpage_url") or url,
        "platform": detect_platform(info.get("webpage_url") or url),
        "raw": info,
    }


def load_thumbnail_image(url, size=(320, 180)):
    """
    Descarga el thumbnail y lo devuelve como PIL.Image redimensionado (o None si falla).
    La conversion a CTkImage/PhotoImage se hace en la UI (hilo principal).
    """
    try:
        import requests
        from PIL import Image
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        img = Image.open(BytesIO(resp.content)).convert("RGB")
        img = img.resize(size, Image.Resampling.LANCZOS)
        return img
    except Exception:
        return None


def download_audio(url, out_dir, progress_cb=None, *, on_format=None):
    """
    Descarga el mejor audio de la URL en out_dir. Devuelve la ruta del archivo final.

    progress_cb(fraction: float|None, status: str) se llama durante la descarga.
    on_format(format_id: str|None) recibe el formato nativo de la pista guardada.
    No se aplica postprocesado ffmpeg: se guarda el contenedor de audio nativo
    (m4a/webm/opus...) que PyAV decodifica directamente.
    """
    os.makedirs(out_dir, exist_ok=True)
    captured = {"path": None, "format_id": None}

    def hook(d):
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            frac = (done / total) if total else None
            speed = _clean(d.get("_speed_str"))
            eta = _clean(d.get("_eta_str"))
            if progress_cb:
                progress = " ".join(part for part in (speed, f"预计剩余 {eta}" if eta else "") if part)
                progress_cb(frac, f"正在下载音频… {progress}".rstrip())
        elif status == "finished":
            captured["path"] = d.get("filename")
            captured["format_id"] = (d.get("info_dict") or {}).get("format_id")
            if progress_cb:
                progress_cb(1.0, "音频下载完成，正在处理…")

    name = "%(title).80s.%(ext)s"
    if on_format:
        # Generic extractor IDs can be just a filename. The URL digest keeps such sources separate.
        source = sha256(url.split("#", 1)[0].encode("utf-8")).hexdigest()[:16]
        name = f"%(title).54s.[{source}-%(extractor_key).18s-%(id).24s-%(format_id).24s].%(ext)s"

    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(out_dir, name),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "restrictfilenames": True,
        "progress_hooks": [hook],
    }
    ffdir = get_ffmpeg_dir()
    if ffdir:
        ydl_opts["ffmpeg_location"] = ffdir

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)

    # Ruta real del archivo descargado.
    path = captured["path"]
    if not path or not os.path.exists(path):
        try:
            path = ydl.prepare_filename(info)
        except Exception:
            path = None
    if not path or not os.path.exists(path):
        raise RuntimeError("找不到已下载的音频文件。")
    if on_format:
        exact_id = captured["format_id"] if path == captured["path"] else None
        if exact_id is None:
            destination = os.path.normcase(os.path.abspath(path))
            for item in info.get("requested_downloads") or ():
                actual_path = item.get("filepath")
                if actual_path and os.path.normcase(os.path.abspath(actual_path)) == destination:
                    exact_id = item.get("format_id")
                    break
        if exact_id is None:
            exact_id = info.get("format_id")
        on_format(str(exact_id) if exact_id is not None else None)
    return path
