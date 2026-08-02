"""
Decodificacion de medios a PCM 16 kHz mono float32 usando PyAV.

Whisper (en cualquiera de sus implementaciones) trabaja siempre a 16 kHz mono.
faster-whisper decodifica internamente con PyAV, pero whisper.cpp espera un
array de floats ya normalizado; su helper propio depende de ffmpeg para todo lo
que no sea WAV. Como el proyecto se apoya en PyAV para no exigir ffmpeg
instalado, aqui hacemos esa conversion nosotros.

Devuelve un numpy.float32 en el rango [-1, 1].
"""
import numpy as np

SAMPLE_RATE = 16000


def decode_pcm16k(path, cancel_check=None, progress_cb=None):
    """
    Decodifica `path` (audio o video, cualquier contenedor soportado por PyAV)
    a un array float32 mono de 16 kHz.

    - cancel_check: callable -> True para abortar (devuelve lo decodificado hasta ahi).
    - progress_cb: progress_cb(fraction 0..1, status) durante la decodificacion.
    """
    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    chunks = []
    cancelled = False

    with av.open(path) as container:
        streams = container.streams.audio
        if not streams:
            raise RuntimeError("El archivo no tiene pista de audio.")
        stream = streams[0]
        stream.thread_type = "AUTO"

        total = float(container.duration or 0) / 1_000_000.0  # AV_TIME_BASE = 1e6
        tb = stream.time_base

        for frame in container.decode(stream):
            if cancel_check and cancel_check():
                cancelled = True
                break
            chunks.extend(_resampled(resampler, frame))
            if progress_cb and total and frame.pts is not None and tb:
                pos = float(frame.pts * tb)
                progress_cb(min(0.999, pos / total), "Decodificando audio...")

        chunks.extend(_resampled(resampler, None))  # flush del resampler

    if not chunks:
        # Al cancelar antes del primer frame no hay nada que decodificar: eso no
        # es un error, es una salida limpia con audio vacio.
        if cancelled:
            return np.zeros(0, dtype=np.float32)
        raise RuntimeError("No se pudo decodificar audio del archivo.")

    pcm = np.concatenate(chunks).astype(np.float32) / 32768.0
    return pcm


def detect_silences(pcm, min_dur=0.15, frame_ms=20, sample_rate=SAMPLE_RATE):
    """
    Silencios reales del audio, por energia RMS. Devuelve [{from, to, t, gap}].

    No se pueden deducir de los tiempos por palabra: whisper.cpp los emite
    contiguos (una palabra termina exactamente donde arranca la siguiente), asi
    que ahi no hay huecos que encontrar aunque la persona haya hecho una pausa.
    Esto mide el audio, que es la fuente de verdad.

    El umbral es relativo al propio material: se toma el percentil 15 de la
    energia como piso de ruido, para que funcione igual en una grabacion limpia
    que en una con aire de fondo.
    """
    if pcm is None or len(pcm) == 0:
        return []

    n = max(1, int(sample_rate * frame_ms / 1000))
    usable = (len(pcm) // n) * n
    if usable < n:
        return []
    frames = pcm[:usable].reshape(-1, n)
    rms = np.sqrt(np.mean(frames.astype(np.float32) ** 2, axis=1))

    floor = float(np.percentile(rms, 15))
    peak = float(np.percentile(rms, 95))
    if peak <= 1e-6:
        return []
    thresh = max(floor * 2.0, peak * 0.06)

    quiet = rms < thresh
    out = []
    min_frames = max(1, int(round(min_dur * 1000 / frame_ms)))
    i = 0
    while i < len(quiet):
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < len(quiet) and quiet[j]:
            j += 1
        if j - i >= min_frames:
            a = i * n / sample_rate
            b = j * n / sample_rate
            out.append({"from": round(a, 3), "to": round(b, 3),
                        "t": round((a + b) / 2, 3), "gap": round(b - a, 3)})
        i = j
    return out


def _resampled(resampler, frame):
    """
    Normaliza la salida de AudioResampler.resample(), que segun la version de
    PyAV devuelve una lista de frames, un frame suelto o None.
    """
    out = resampler.resample(frame)
    if out is None:
        return []
    if not isinstance(out, (list, tuple)):
        out = [out]
    return [f.to_ndarray().reshape(-1) for f in out if f is not None]
