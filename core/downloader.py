"""
Descarga y extraccion de metadata via yt-dlp (YouTube y +1000 sitios).

- fetch_info(url): metadata para el preview (titulo, autor, descripcion, thumbnail,
  duracion, plataforma) sin descargar.
- download_audio(url, out_dir, progress_cb): descarga el mejor audio disponible y
  devuelve la ruta del archivo. faster-whisper luego lo decodifica directo (sin
  necesitar ffmpeg externo).

Patron reutilizado de Youtube-Video-MP3-Downlaoder/youtube_downloader.py
(fetch_info, load_thumbnail, progress_hook).
"""
import os
import re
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
        "extract_flat": False,
    }
    ffdir = get_ffmpeg_dir()
    if ffdir:
        ydl_opts["ffmpeg_location"] = ffdir

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    # Si es playlist y llega con 'entries', tomamos el primer video.
    if info.get("entries"):
        info = info["entries"][0]

    return {
        "title": info.get("title") or "Sin titulo",
        "uploader": info.get("uploader") or info.get("channel") or info.get("uploader_id") or "Desconocido",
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


def download_audio(url, out_dir, progress_cb=None):
    """
    Descarga el mejor audio de la URL en out_dir. Devuelve la ruta del archivo final.

    progress_cb(fraction: float|None, status: str) se llama durante la descarga.
    No se aplica postprocesado ffmpeg: se guarda el contenedor de audio nativo
    (m4a/webm/opus...) que faster-whisper decodifica directamente.
    """
    os.makedirs(out_dir, exist_ok=True)
    captured = {"path": None}

    def hook(d):
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            frac = (done / total) if total else None
            speed = _clean(d.get("_speed_str"))
            eta = _clean(d.get("_eta_str"))
            if progress_cb:
                progress_cb(frac, f"Descargando audio... {speed}  ETA {eta}".strip())
        elif status == "finished":
            captured["path"] = d.get("filename")
            if progress_cb:
                progress_cb(1.0, "Descarga completa, procesando...")

    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(out_dir, "%(title).80s.%(ext)s"),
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
        raise RuntimeError("No se pudo localizar el archivo de audio descargado.")
    return path
