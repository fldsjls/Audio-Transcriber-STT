"""
Fachada de transcripcion (STT local). Elige el backend segun la plataforma:

  Windows / Linux  ->  faster-whisper (CTranslate2)   GPU = CUDA
  macOS            ->  whisper.cpp (GGML)             GPU = Metal

Motivo: CTranslate2 no tiene backend Metal ni esta previsto que lo tenga, asi
que en Apple Silicon la GPU solo es accesible via whisper.cpp. Ambos backends
exponen la misma interfaz (load / transcribe con callbacks de segmento y
progreso), de modo que app.py no sabe cual esta corriendo.

Un mismo checkout funciona en las dos maquinas: requirements.txt instala el
motor que corresponde con markers de plataforma y aqui se autodetecta.

Modelos disponibles: los publica el backend activo (AVAILABLE_MODELS).
"""
import importlib.util
import sys


def _has(module_name):
    """Comprueba si un modulo es importable sin llegar a importarlo."""
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _pick_backend():
    """
    Devuelve el modulo de backend a usar. En macOS se prefiere whisper.cpp
    (unico con GPU); en el resto, faster-whisper (unico con CUDA).
    """
    from . import stt_faster_whisper, stt_whispercpp

    mac_first = sys.platform == "darwin"
    order = [stt_whispercpp, stt_faster_whisper] if mac_first else \
            [stt_faster_whisper, stt_whispercpp]

    for mod in order:
        if mod.available():
            return mod
    # Ninguno instalado: se devuelve el preferido igual, para que el error salte
    # con un mensaje util al cargar el modelo y no al arrancar la UI.
    return order[0]


BACKEND = _pick_backend()
BACKEND_NAME = BACKEND.name if hasattr(BACKEND, "name") else BACKEND.__name__

AVAILABLE_MODELS = BACKEND.AVAILABLE_MODELS
DEFAULT_MODEL = BACKEND.DEFAULT_MODEL
GPU_LABEL = BACKEND.GPU_LABEL

# Modelo al que caer si se pide traducir con uno que no sabe hacerlo.
TRANSLATE_FALLBACK = BACKEND.TRANSLATE_FALLBACK


def supports_translate(model_name):
    """
    True si el modelo puede ejecutar la tarea 'translate' de Whisper.

    Ojo: esa tarea traduce SIEMPRE hacia ingles, nunca a otro idioma. Para
    cualquier otro destino se usa core.translator (via CLI del agente).
    """
    return BACKEND.supports_translate(model_name or DEFAULT_MODEL)

# Opciones del selector "Dispositivo" en la UI. El token interno es neutro
# ('gpu'), asi que la misma logica sirve para CUDA y para Metal.
DEVICE_CHOICES = {"Auto": "auto", GPU_LABEL: "gpu", "CPU": "cpu"}

_DEVICE_LABELS = {"cuda": "GPU (CUDA)", "metal": "GPU (Metal)", "cpu": "CPU"}

# Alias historicos: hasta el port a Mac la UI mandaba 'cuda' directamente.
_DEVICE_ALIASES = {"cuda": "gpu", "metal": "gpu", "gpu": "gpu",
                   "cpu": "cpu", "auto": "auto"}


def gpu_available():
    """True si hay GPU utilizable por el backend activo (CUDA o Metal)."""
    return BACKEND.gpu_available()


def device_label(device):
    """Nombre legible del dispositivo devuelto por load() ('cuda'/'metal'/'cpu')."""
    return _DEVICE_LABELS.get(device, str(device).upper())


def is_gpu(device):
    return device in ("cuda", "metal")


class Transcriber:
    """
    Mantiene un modelo cargado y lo reutiliza entre transcripciones.
    Delega en el backend de la plataforma.
    """

    def __init__(self):
        self._backend = BACKEND.Backend()

    @property
    def active_device(self):
        return self._backend.active_device

    @property
    def model(self):
        return self._backend.model

    def load(self, model_name=None, device="auto", log_cb=None,
             word_timestamps=False):
        """
        Carga (o reutiliza) el modelo. device: 'auto' | 'gpu' | 'cpu'
        (se aceptan tambien los alias 'cuda' y 'metal').
        Devuelve el dispositivo realmente usado: 'cuda', 'metal' o 'cpu'.
        """
        device = _DEVICE_ALIASES.get(device, "auto")
        if not model_name:
            model_name = DEFAULT_MODEL
        if model_name not in AVAILABLE_MODELS and log_cb:
            log_cb(f"Aviso: '{model_name}' no esta en la lista de {BACKEND_NAME}; "
                   f"se intentara igualmente.")
        return self._backend.load(model_name, device, log_cb=log_cb,
                                  word_timestamps=word_timestamps)

    def transcribe(self, audio_path, language=None, vad_filter=True,
                   segment_cb=None, progress_cb=None, cancel_check=None,
                   translate=False, log_cb=None, word_timestamps=False):
        """
        Transcribe el archivo. Devuelve dict:
          {text, segments:[{start,end,text}], language, duration}

        translate=True usa la tarea 'translate' del modelo, que produce ingles
        cualquiera sea el idioma del audio (no sirve para otros destinos).
        """
        return self._backend.transcribe(
            audio_path,
            language=language,
            vad_filter=vad_filter,
            segment_cb=segment_cb,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
            translate=translate,
            log_cb=log_cb,
            word_timestamps=word_timestamps,
        )
