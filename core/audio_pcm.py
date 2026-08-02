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
