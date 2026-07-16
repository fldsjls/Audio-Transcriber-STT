"""
Wrapper de faster-whisper (STT local).

- Registra los DLLs de CUDA (cuBLAS/cuDNN de los paquetes pip nvidia-*-cu12) en
  Windows ANTES de importar faster_whisper, para que device='cuda' funcione.
- Carga el modelo con fallback automatico a CPU (int8) si la GPU no esta disponible
  o si falla la inicializacion de CUDA.
- Transcribe emitiendo progreso (segment.end / duracion) y streaming del texto parcial.

Modelos soportados (selector en la UI):
  tiny, base, small, medium, large-v3, large-v3-turbo, distil-large-v3
"""
import os
import glob
import ctypes

# Silenciar avisos ruidosos de HuggingFace (symlinks en Windows / token).
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

# --- Habilitar CUDA en Windows (debe ir ANTES de importar faster_whisper) ---
# Los DLLs de cuBLAS/cuDNN vienen en los paquetes pip 'nvidia-*-cu12', dentro de
# site-packages/nvidia/<lib>/bin. No basta con add_dll_directory: ctranslate2 los
# busca por nombre en un contexto donde ese search-path no aplica, asi que ademas
# los PRECARGAMOS por ruta completa (ctypes.WinDLL) para que ya esten en el proceso.
def _register_cuda_dlls():
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return
    try:
        import nvidia  # namespace package (nvidia.__file__ es None; usar __path__)
    except Exception:
        return
    roots = list(getattr(nvidia, "__path__", []))
    if not roots:
        return

    # 1) Registrar todas las carpetas .../nvidia/*/bin
    for root in roots:
        for bin_dir in glob.glob(os.path.join(root, "*", "bin")):
            try:
                os.add_dll_directory(bin_dir)
            except Exception:
                pass

    # 2) Precargar los DLLs criticos (orden: dependencias primero)
    preload = [
        os.path.join("cublas", "bin", "cublasLt64_12.dll"),
        os.path.join("cublas", "bin", "cublas64_12.dll"),
        os.path.join("cudnn", "bin", "cudnn64_9.dll"),
    ]
    for root in roots:
        for rel in preload:
            for f in glob.glob(os.path.join(root, rel)):
                try:
                    ctypes.WinDLL(f)
                except OSError:
                    pass


_register_cuda_dlls()

from faster_whisper import WhisperModel  # noqa: E402

# Directorio local de cache de modelos (evita depender de HF_HOME global).
_MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")

AVAILABLE_MODELS = [
    "large-v3",
    "large-v3-turbo",
    "distil-large-v3",
    "medium",
    "small",
    "base",
    "tiny",
]


def gpu_available():
    """Heuristica rapida: ¿hay una GPU CUDA utilizable por ctranslate2?"""
    try:
        from ctranslate2 import get_cuda_device_count
        return get_cuda_device_count() > 0
    except Exception:
        return False


class Transcriber:
    """
    Mantiene un modelo cargado y lo reutiliza entre transcripciones.
    Recarga solo si cambian modelo/dispositivo.
    """

    def __init__(self):
        self.model = None
        self._key = None          # (model_name, device, compute_type)
        self.active_device = None

    def load(self, model_name="large-v3", device="auto", log_cb=None):
        """
        Carga (o reutiliza) el modelo. device: 'auto' | 'cuda' | 'cpu'.
        Devuelve el dispositivo realmente usado ('cuda' o 'cpu').
        """
        def log(msg):
            if log_cb:
                log_cb(msg)

        want_cuda = device == "cuda" or (device == "auto" and gpu_available())

        attempts = []
        if want_cuda:
            attempts.append(("cuda", "float16"))
            attempts.append(("cuda", "int8_float16"))  # fallback si falta VRAM
        attempts.append(("cpu", "int8"))                # fallback final

        last_err = None
        for dev, compute in attempts:
            key = (model_name, dev, compute)
            if self.model is not None and self._key == key:
                return self.active_device
            try:
                log(f"Cargando modelo '{model_name}' en {dev} ({compute})...")
                model = WhisperModel(
                    model_name,
                    device=dev,
                    compute_type=compute,
                    download_root=_MODELS_DIR,
                )
                self.model = model
                self._key = key
                self.active_device = dev
                log(f"Modelo listo en {dev.upper()} ({compute}).")
                return dev
            except Exception as e:
                last_err = e
                log(f"No se pudo usar {dev}/{compute}: {e}")
                continue

        raise RuntimeError(f"No se pudo cargar el modelo Whisper. Ultimo error: {last_err}")

    def transcribe(
        self,
        audio_path,
        language=None,          # None = autodeteccion; 'es', 'en', ...
        vad_filter=True,
        segment_cb=None,        # segment_cb(start, end, text)
        progress_cb=None,       # progress_cb(fraction 0..1, status)
        cancel_check=None,      # callable -> True para abortar
    ):
        """
        Transcribe el archivo. Devuelve dict:
          {text, segments:[{start,end,text}], language, duration}
        """
        if self.model is None:
            raise RuntimeError("Modelo no cargado. Llama a load() primero.")

        segments_iter, info = self.model.transcribe(
            audio_path,
            language=language,
            vad_filter=vad_filter,
            beam_size=5,
        )

        total = info.duration or 0
        detected = info.language
        collected = []
        parts = []

        if progress_cb:
            lang_txt = f"idioma: {detected}" if detected else ""
            progress_cb(0.0, f"Transcribiendo... {lang_txt}".strip())

        for seg in segments_iter:
            if cancel_check and cancel_check():
                break
            item = {"start": seg.start, "end": seg.end, "text": seg.text.strip()}
            collected.append(item)
            parts.append(item["text"])
            if segment_cb:
                segment_cb(seg.start, seg.end, item["text"])
            if progress_cb and total:
                frac = min(0.999, (seg.end or 0) / total)
                progress_cb(frac, f"Transcribiendo... {_fmt_ts(seg.end)} / {_fmt_ts(total)}")

        if progress_cb:
            progress_cb(1.0, "Transcripcion completada.")

        return {
            "text": " ".join(parts).strip(),
            "segments": collected,
            "language": detected,
            "duration": total,
        }


def _fmt_ts(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"
