"""
Backend STT sobre faster-whisper / CTranslate2 (Windows y Linux).

- GPU via CUDA (float16, con fallback a int8_float16 si falta VRAM).
- CPU via int8 como ultimo recurso.
- En Windows registra los DLLs de cuBLAS/cuDNN (paquetes pip nvidia-*-cu12)
  ANTES de importar faster_whisper, porque si no ctranslate2 no los encuentra.

CTranslate2 no tiene backend Metal, asi que en macOS este backend solo daria
CPU; ahi se usa core.stt_whispercpp en su lugar.
"""
import os
import glob
import ctypes

# Silenciar avisos ruidosos de HuggingFace (symlinks en Windows / token).
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

AVAILABLE_MODELS = [
    "large-v3",
    "large-v3-turbo",
    "distil-large-v3",
    "medium",
    "small",
    "base",
    "tiny",
]

DEFAULT_MODEL = "large-v3"
GPU_LABEL = "GPU (CUDA)"
name = "faster-whisper"

_MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")

# Modelos que NO saben traducir a ingles. turbo esta fine-tuneado solo para
# transcribir; distil-large-v3 ademas es solo-ingles.
NO_TRANSLATE = {"large-v3-turbo", "distil-large-v3"}
TRANSLATE_FALLBACK = "large-v3"


def supports_translate(model_name):
    """True si el modelo puede ejecutar la tarea 'translate' (audio -> ingles)."""
    return model_name not in NO_TRANSLATE and not model_name.endswith(".en")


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


def available():
    """True si faster-whisper esta instalado (sin llegar a importarlo)."""
    import importlib.util
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except (ImportError, ValueError):
        return False


def gpu_available():
    """Heuristica rapida: hay una GPU CUDA utilizable por ctranslate2?"""
    try:
        from ctranslate2 import get_cuda_device_count
        return get_cuda_device_count() > 0
    except Exception:
        return False


_WhisperModel = None


def _import_whisper_model():
    global _WhisperModel
    if _WhisperModel is None:
        _register_cuda_dlls()
        from faster_whisper import WhisperModel
        _WhisperModel = WhisperModel
    return _WhisperModel


class Backend:
    """
    Mantiene un modelo cargado y lo reutiliza entre transcripciones.
    Recarga solo si cambian modelo/dispositivo.
    """

    name = "faster-whisper"

    def __init__(self):
        self.model = None
        self._key = None          # (model_name, device, compute_type)
        self.active_device = None

    def load(self, model_name=DEFAULT_MODEL, device="auto", log_cb=None,
             word_timestamps=False):
        """
        Carga (o reutiliza) el modelo. device: 'auto' | 'gpu' | 'cpu'.
        Devuelve el dispositivo realmente usado ('cuda' o 'cpu').
        """
        def log(msg):
            if log_cb:
                log_cb(msg)

        WhisperModel = _import_whisper_model()
        want_cuda = device == "gpu" or (device == "auto" and gpu_available())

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
        translate=False,        # True -> tarea 'translate' (SIEMPRE hacia ingles)
        log_cb=None,            # aceptado por simetria con el backend whisper.cpp
        word_timestamps=False,  # True -> ademas devuelve result['words']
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
            task="translate" if translate else "transcribe",
            word_timestamps=word_timestamps,
        )

        total = info.duration or 0
        detected = info.language
        collected = []
        parts = []
        words = []

        if progress_cb:
            lang_txt = f"idioma: {detected}" if detected else ""
            progress_cb(0.0, f"Transcribiendo... {lang_txt}".strip())

        for seg in segments_iter:
            if cancel_check and cancel_check():
                break
            item = {"start": seg.start, "end": seg.end, "text": seg.text.strip()}
            collected.append(item)
            parts.append(item["text"])
            for w in (getattr(seg, "words", None) or []):
                txt = (w.word or "").strip()
                if txt:
                    words.append({"start": w.start, "end": w.end, "text": txt})
            if segment_cb:
                segment_cb(seg.start, seg.end, item["text"])
            if progress_cb and total:
                frac = min(0.999, (seg.end or 0) / total)
                progress_cb(frac, f"Transcribiendo... {_fmt_ts(seg.end)} / {_fmt_ts(total)}")

        if progress_cb:
            progress_cb(1.0, "Transcripcion completada.")

        result = {
            "text": " ".join(parts).strip(),
            "segments": collected,
            "language": detected,
            "duration": total,
        }
        if word_timestamps:
            result["words"] = words
        return result


def _fmt_ts(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"
