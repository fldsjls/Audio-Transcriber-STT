"""
Backend STT sobre whisper.cpp / GGML (macOS con aceleracion Metal).

CTranslate2 -el motor de faster-whisper- solo tiene backends CPU y CUDA, asi
que en Apple Silicon no hay forma de usar la GPU con el. whisper.cpp si trae
backend Metal nativo, y su binding pywhispercpp expone justo lo que la app
necesita: callback por segmento (transcripcion en vivo) y abort callback
(cancelacion), igual que el iterador de faster-whisper.

El audio se decodifica con PyAV (core.audio_pcm) y se pasa como array, para no
depender de ffmpeg instalado como si haria pywhispercpp._load_audio().
"""
import os
import subprocess
import sys

from . import audio_pcm

# whisper.cpp usa nombres GGML. Se ofrecen tambien las variantes cuantizadas,
# que en Apple Silicon dan practicamente la misma calidad ocupando la mitad.
AVAILABLE_MODELS = [
    "large-v3-turbo",
    "large-v3-turbo-q5_0",
    "large-v3",
    "large-v3-q5_0",
    "medium",
    "small",
    "base",
    "tiny",
]

# En Metal, turbo rinde ~30x tiempo real con calidad muy cercana a large-v3.
DEFAULT_MODEL = "large-v3-turbo"
GPU_LABEL = "GPU (Metal)"
name = "whisper.cpp"

# Equivalencias para nombres que existen en faster-whisper pero no en whisper.cpp
# (util al abrir en Mac un historial creado en Windows).
_MODEL_ALIASES = {
    "distil-large-v3": "large-v3-turbo",
}

# Modelos que NO saben traducir a ingles: turbo esta fine-tuneado solo para
# transcribir y con task=translate devuelve texto roto, sin fallar. Verificado
# en un M4 Pro: pedirle traduccion escupe el idioma original destrozado.
NO_TRANSLATE = {"large-v3-turbo", "large-v3-turbo-q5_0", "large-v3-turbo-q8_0",
                "distil-large-v3"}
TRANSLATE_FALLBACK = "large-v3"


def supports_translate(model_name):
    """True si el modelo puede ejecutar la tarea 'translate' (audio -> ingles)."""
    resolved = _MODEL_ALIASES.get(model_name, model_name)
    return resolved not in NO_TRANSLATE and not resolved.endswith(".en")


# --- Alineacion DTW para timestamps por palabra ---
# whisper.cpp necesita saber que cabezas de atencion usar para alinear, y eso
# depende de la arquitectura del modelo. Con el preset equivocado los tiempos
# salen corridos, sin dar error.
_DTW_PRESETS = {
    "tiny": "WHISPER_AHEADS_TINY", "tiny.en": "WHISPER_AHEADS_TINY_EN",
    "base": "WHISPER_AHEADS_BASE", "base.en": "WHISPER_AHEADS_BASE_EN",
    "small": "WHISPER_AHEADS_SMALL", "small.en": "WHISPER_AHEADS_SMALL_EN",
    "medium": "WHISPER_AHEADS_MEDIUM", "medium.en": "WHISPER_AHEADS_MEDIUM_EN",
    "large-v1": "WHISPER_AHEADS_LARGE_V1",
    "large-v2": "WHISPER_AHEADS_LARGE_V2",
    "large-v3": "WHISPER_AHEADS_LARGE_V3",
    "large-v3-turbo": "WHISPER_AHEADS_LARGE_V3_TURBO",
}

_QUANT_SUFFIXES = ("-q5_0", "-q5_1", "-q8_0")


def _base_model(model_name):
    """'large-v3-turbo-q5_0' -> 'large-v3-turbo' (las cuantizadas comparten arquitectura)."""
    for suf in _QUANT_SUFFIXES:
        if model_name.endswith(suf):
            return model_name[: -len(suf)]
    return model_name


def _dtw_context(model_name):
    """context_params para alinear por palabra, o {} si el modelo no tiene preset."""
    import _pywhispercpp as pw
    preset = _DTW_PRESETS.get(_base_model(model_name))
    if not preset or not hasattr(pw, preset):
        return {}
    return {
        "dtw_token_timestamps": True,
        "dtw_aheads_preset": getattr(pw, preset),
        "dtw_mem_size": 128 * 1024 * 1024,
    }

_MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")

# Modelo Silero para el VAD de whisper.cpp (equivalente a vad_filter de
# faster-whisper). Son ~900 KB y se descargan una sola vez, bajo demanda.
_VAD_FILE = "ggml-silero-v5.1.2.bin"
_VAD_URL = f"https://huggingface.co/ggml-org/whisper-vad/resolve/main/{_VAD_FILE}"


def available():
    """True si pywhispercpp esta instalado (sin llegar a importarlo)."""
    import importlib.util
    try:
        return importlib.util.find_spec("pywhispercpp") is not None
    except (ImportError, ValueError):
        return False


def gpu_available():
    """True si hay GPU Metal utilizable (Apple Silicon con pywhispercpp instalado)."""
    if sys.platform != "darwin":
        return False
    import platform
    if platform.machine() not in ("arm64", "aarch64"):
        return False       # Macs Intel: whisper.cpp corre, pero sin Metal util
    return available()


def _perf_cores():
    """Nucleos de rendimiento (los 'P'), que es lo que conviene darle a GGML."""
    try:
        out = subprocess.run(["sysctl", "-n", "hw.perflevel0.logicalcpu"],
                             capture_output=True, text=True, timeout=2)
        n = int(out.stdout.strip())
        if n > 0:
            return n
    except Exception:
        pass
    return max(1, (os.cpu_count() or 4) // 2)


def _ensure_vad_model(log):
    """Ruta al modelo Silero, descargandolo si hace falta. None si no se pudo."""
    path = os.path.join(_MODELS_DIR, _VAD_FILE)
    if os.path.isfile(path):
        return path
    try:
        import requests
        os.makedirs(_MODELS_DIR, exist_ok=True)
        log(f"Descargando modelo VAD ({_VAD_FILE})...")
        tmp = path + ".part"
        with requests.get(_VAD_URL, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    fh.write(chunk)
        os.replace(tmp, path)
        return path
    except Exception as e:
        log(f"No se pudo obtener el modelo VAD ({e}). Se continua sin VAD.")
        return None


class Backend:
    """
    Mantiene un modelo whisper.cpp cargado y lo reutiliza entre transcripciones.
    Recarga solo si cambian modelo/dispositivo.
    """

    name = "whisper.cpp"

    def __init__(self):
        self.model = None
        self._key = None          # (model_name, use_gpu, word_timestamps)
        self.active_device = None

    def load(self, model_name=DEFAULT_MODEL, device="auto", log_cb=None,
             word_timestamps=False):
        """
        Carga (o reutiliza) el modelo. device: 'auto' | 'gpu' | 'cpu'.
        Devuelve el dispositivo realmente usado ('metal' o 'cpu').

        word_timestamps activa la alineacion DTW, que se configura al crear el
        contexto: por eso forma parte de la clave de cache y cambiarlo recarga.
        """
        def log(msg):
            if log_cb:
                log_cb(msg)

        from pywhispercpp.model import Model

        resolved = _MODEL_ALIASES.get(model_name, model_name)
        if resolved != model_name:
            log(f"'{model_name}' no existe en whisper.cpp; se usa '{resolved}'.")

        want_gpu = device == "gpu" or (device == "auto" and gpu_available())

        attempts = [(True, "metal"), (False, "cpu")] if want_gpu else [(False, "cpu")]

        dtw = _dtw_context(resolved) if word_timestamps else {}
        if word_timestamps and not dtw:
            log(f"Aviso: no hay preset de alineacion DTW para '{resolved}'; "
                f"los tiempos por palabra seran menos precisos.")

        last_err = None
        for use_gpu, dev_name in attempts:
            key = (resolved, use_gpu, bool(word_timestamps))
            if self.model is not None and self._key == key:
                return self.active_device
            try:
                log(f"Cargando modelo '{resolved}' en {dev_name}...")
                os.makedirs(_MODELS_DIR, exist_ok=True)
                model = Model(
                    resolved,
                    models_dir=_MODELS_DIR,
                    context_params={"use_gpu": use_gpu, **dtw},
                    redirect_whispercpp_logs_to=None,   # silenciar el ruido de ggml
                    n_threads=_perf_cores(),
                    print_realtime=False,
                    print_progress=False,
                    print_timestamps=False,
                )
                self.model = model
                self._key = key
                self.active_device = dev_name
                log(f"Modelo listo en {dev_name.upper()} ({_perf_cores()} hilos).")
                return dev_name
            except Exception as e:
                last_err = e
                log(f"No se pudo usar {dev_name}: {e}")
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
        log_cb=None,            # log_cb(msg) para avisos (VAD, traduccion)
        word_timestamps=False,  # True -> ademas devuelve result['words']
    ):
        """
        Transcribe el archivo. Devuelve dict:
          {text, segments:[{start,end,text}], language, duration}
        """
        if self.model is None:
            raise RuntimeError("Modelo no cargado. Llama a load() primero.")

        def log(msg):
            if log_cb:
                log_cb(msg)

        if progress_cb:
            progress_cb(0.0, "Decodificando audio...")
        pcm = audio_pcm.decode_pcm16k(
            audio_path, cancel_check=cancel_check,
            progress_cb=(lambda f, s: progress_cb(f * 0.05, s)) if progress_cb else None,
        )
        total = len(pcm) / float(audio_pcm.SAMPLE_RATE)

        if len(pcm) == 0 or (cancel_check and cancel_check()):
            return {"text": "", "segments": [], "language": language, "duration": total}

        # whisper.cpp no expone el idioma detectado tras transcribir, asi que
        # cuando el usuario pide autodeteccion lo resolvemos antes (solo mira
        # los primeros 30 s, es una pasada de encoder).
        from pywhispercpp.utils import redirect_stderr

        detected = language
        if not language:
            try:
                with redirect_stderr(None):
                    (lang, _prob), _all = self.model.auto_detect_language(
                        pcm[: 30 * audio_pcm.SAMPLE_RATE])
                detected = lang
            except Exception:
                detected = None

        params = {
            "language": detected or "auto",
            "translate": bool(translate),
            "print_realtime": False,
            "print_progress": False,
            # SIEMPRE explicito: whisper.cpp conserva los params entre llamadas
            # sobre el mismo modelo, asi que omitir 'vad' no lo apaga, lo deja
            # como quedo la vez anterior.
            "vad": False,
        }
        # VAD y 'translate' no conviven: con el VAD activo whisper.cpp ignora la
        # tarea de traduccion y transcribe igual, sin avisar. Verificado con
        # large-v3 sobre el mismo audio: vad=False traduce, vad=True no.
        if vad_filter and translate:
            log("VAD desactivado: con VAD activo whisper.cpp ignora la traduccion.")
        elif vad_filter:
            vad_path = _ensure_vad_model(log)
            if vad_path:
                params["vad"] = True
                params["vad_model_path"] = vad_path

        # Un segmento por palabra: es la forma de sacar tiempos por palabra de
        # whisper.cpp. Las frases se reconstruyen despues agrupando por
        # puntuacion, asi que sigue habiendo segmentos normales igual.
        if word_timestamps:
            params.update(token_timestamps=True, max_len=1, split_on_word=True)

        collected = []
        parts = []

        def on_segment(seg):
            # Este callback lo invoca C++: si lanza, rompe la transcripcion entera.
            try:
                item = {"start": seg.t0 / 100.0, "end": seg.t1 / 100.0,
                        "text": (seg.text or "").strip()}
                if not item["text"]:
                    return
                collected.append(item)
                parts.append(item["text"])
                if segment_cb:
                    segment_cb(item["start"], item["end"], item["text"])
                if progress_cb and total:
                    frac = min(0.999, max(0.05, item["end"] / total))
                    progress_cb(frac, f"Transcribiendo... {_fmt_ts(item['end'])} / {_fmt_ts(total)}")
            except Exception:
                pass

        if progress_cb:
            lang_txt = f"idioma: {detected}" if detected else ""
            progress_cb(0.05, f"Transcribiendo... {lang_txt}".strip())

        # whisper.cpp escupe trazas de ggml/VAD por stderr en cada segmento; el
        # log util de la app va por log_cb, asi que se silencia el ruido. Los
        # errores reales llegan como excepcion de Python, no por stderr.
        with redirect_stderr(None):
            self.model.transcribe(
                pcm,
                new_segment_callback=on_segment,
                abort_callback=(lambda: bool(cancel_check())) if cancel_check else None,
                **params,
            )

        if progress_cb:
            progress_cb(1.0, "Transcripcion completada.")

        if word_timestamps:
            words = [w for w in collected if w["text"]]
            segments = group_words(words)
            return {
                "text": " ".join(w["text"] for w in words).strip(),
                "segments": segments,
                "words": words,
                "language": detected,
                "duration": total,
            }

        return {
            "text": " ".join(parts).strip(),
            "segments": collected,
            "language": detected,
            "duration": total,
        }


_SENT_END = (".", "?", "!", "…", ":", "؟", "。", "？", "！")


def group_words(words, max_gap=0.7, max_words=40):
    """
    Reconstruye segmentos tipo frase a partir de palabras sueltas.

    Con max_len=1 whisper.cpp devuelve un segmento por palabra, asi que las
    frases hay que rearmarlas: se cierra en puntuacion final, en un silencio
    largo, o al pasarse de largo (para que un audio sin puntuacion no genere
    un unico segmento gigante).
    """
    segments = []
    cur = []
    for i, w in enumerate(words):
        cur.append(w)
        text = w["text"]
        gap_next = (words[i + 1]["start"] - w["end"]) if i + 1 < len(words) else None
        close = (text.endswith(_SENT_END)
                 or (gap_next is not None and gap_next > max_gap)
                 or len(cur) >= max_words
                 or i == len(words) - 1)
        if close:
            segments.append({
                "start": cur[0]["start"],
                "end": cur[-1]["end"],
                "text": " ".join(x["text"] for x in cur).strip(),
            })
            cur = []
    return segments


def _fmt_ts(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"
