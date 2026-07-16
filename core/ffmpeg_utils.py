"""
Localizacion (opcional) de ffmpeg y extraccion de audio.

El flujo principal de transcripcion NO necesita ffmpeg: faster-whisper usa 'av'
(PyAV, con ffmpeg embebido) para decodificar audio y video. ffmpeg solo se usa
para funciones opcionales: guardar/extraer audio a WAV y como 'ffmpeg_location'
de yt-dlp cuando se quiere postprocesar.

Se auto-detecta el binario incluido en el proyecto hermano
'Youtube-Video-MP3-Downlaoder/ffmpeg' para no requerir instalacion global.
"""
import os
import sys
import shutil
import subprocess

# Carpetas candidatas donde buscar 'ffmpeg.exe' / 'ffmpeg'.
def _candidate_dirs():
    here = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(here)          # .../Audio-Transcriber-STT
    clones_root = os.path.dirname(project_root)    # .../clones
    dirs = [
        os.path.join(project_root, "ffmpeg"),
        # Proyecto hermano con ffmpeg incluido (~/clones/Youtube-Video-MP3-Downlaoder/ffmpeg)
        os.path.join(clones_root, "Youtube-Video-MP3-Downlaoder", "ffmpeg"),
    ]
    if getattr(sys, "frozen", False):  # PyInstaller
        dirs.insert(0, os.path.join(sys._MEIPASS, "ffmpeg"))
    return dirs


def _exe_name(base):
    return base + ".exe" if os.name == "nt" else base


def get_ffmpeg_dir():
    """Devuelve la carpeta que contiene ffmpeg/ffprobe, o None si no se encuentra."""
    for d in _candidate_dirs():
        if os.path.isfile(os.path.join(d, _exe_name("ffmpeg"))):
            return d
    return None


def get_ffmpeg_path():
    """Ruta completa al ejecutable ffmpeg (carpeta local, hermano, o PATH). None si no hay."""
    d = get_ffmpeg_dir()
    if d:
        return os.path.join(d, _exe_name("ffmpeg"))
    return shutil.which("ffmpeg")


def has_ffmpeg():
    return get_ffmpeg_path() is not None


def extract_audio_wav(input_path, output_path, sample_rate=16000, mono=True):
    """
    Extrae/convierte el audio de un archivo a WAV PCM 16-bit (16 kHz mono por defecto,
    el formato ideal para Whisper). Requiere ffmpeg disponible.

    Devuelve output_path. Lanza RuntimeError si no hay ffmpeg o si falla.
    """
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("ffmpeg no disponible para extraer audio.")

    cmd = [
        ffmpeg, "-y",
        "-i", input_path,
        "-vn",                          # sin video
        "-ac", "1" if mono else "2",    # canales
        "-ar", str(sample_rate),        # sample rate
        "-c:a", "pcm_s16le",            # WAV PCM 16-bit
        output_path,
    ]
    creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    proc = subprocess.run(
        cmd, capture_output=True, text=True, creationflags=creationflags
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg fallo al extraer audio:\n{proc.stderr[-800:]}")
    return output_path
