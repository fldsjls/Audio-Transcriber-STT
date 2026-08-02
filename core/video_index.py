"""
Paquete de video: transcripcion + indice por palabra + frames, para que un
agente pueda editar un video sin verlo.

La idea: el trabajo pesado (decodificar, transcribir, alinear, extraer frames)
se hace aca en local, y el agente recibe datos ya digeridos.

El punto no obvio es el presupuesto de imagenes. Un frame de 1024x576 son unos
1000 tokens, asi que un video de 10 minutos a 1 frame por segundo son ~600.000
tokens solo en mirar: inviable. Por eso el paquete trae HOJAS DE CONTACTO
(grillas de 25 miniaturas con el timecode quemado en cada celda): el agente ve
25 momentos por imagen, ~40 veces mas barato por momento, y despues pide el
frame completo solo de los instantes que le importan:

    python -m core.video_index frame <paquete> 123.4

Estructura generada:
    manifest.json    metadata del video + indice de archivos
    words.json       [{i, t0, t1, w}] toda palabra con su entrada y salida
    segments.json    frases, con el rango de palabras que abarcan
    cuts.json        silencios entre palabras = puntos de corte seguros
    transcript.txt   texto plano con [mm:ss], para leer de un vistazo
    frames/          hojas de contacto y frames sueltos
    README.md        el contrato, para que el agente sepa que esta leyendo
"""
import json
import os
import re
import sys

SHEET_COLS = 5
SHEET_ROWS = 5
CELL_W = 320
CELL_H = 180
LABEL_H = 22
MAX_FRAMES = 50          # 2 hojas de contacto
MIN_CUT_GAP = 0.12       # silencio minimo (s) para considerarlo corte seguro


# ---------------------------------------------------------------- utilidades
def fmt_ts(seconds, ms=False):
    seconds = max(0.0, float(seconds or 0))
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    base = f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    if ms:
        return f"{base}.{int(round((seconds % 1) * 1000)):03d}"
    return base


def slugify(name, maxlen=60):
    s = re.sub(r"[^\w\s-]", "", (name or "video"), flags=re.UNICODE).strip()
    s = re.sub(r"[\s_-]+", "-", s)
    return (s[:maxlen] or "video").lower()


def mov_rotation(path):
    """
    Grados de rotacion declarados en el contenedor (0, 90, 180, 270).

    Los videos de celular se graban en horizontal y se marcan como verticales
    con una matriz de rotacion en el atomo 'tkhd'. PyAV 18 no expone esa side
    data, y sin ella los frames salen acostados y el render sale mal orientado,
    en silencio. Se parsea el contenedor a mano para no depender de ffprobe:
    los frames tienen que salir derechos aunque no haya ffmpeg instalado.
    """
    import math
    import struct

    def walk(f, end, want, depth=0):
        while f.tell() + 8 <= end and depth < 6:
            head = f.read(8)
            if len(head) < 8:
                return None
            size, typ = struct.unpack(">I4s", head)
            start = f.tell() - 8
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0]
            elif size == 0:
                size = end - start
            if size < 8:
                return None
            box_end = min(start + size, end)
            if typ in (b"moov", b"trak"):
                got = walk(f, box_end, want, depth + 1)
                if got is not None:
                    return got
            elif typ == want:
                return _tkhd_rotation(f.read(box_end - f.tell()))
            f.seek(box_end)
        return None

    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(0)
            rot = walk(f, size, b"tkhd")
        return rot if rot is not None else 0
    except OSError:
        return 0


def _tkhd_rotation(body):
    """
    Rotacion desde el cuerpo de un 'tkhd'. Devuelve None si la pista no es de
    video (las de audio traen ancho/alto en cero).
    """
    import math
    import struct

    if len(body) < 4:
        return None
    version = body[0]
    # version 0 usa campos de 32 bits; version 1, de 64.
    off = 4 + (8 * 3 + 4 if version == 1 else 4 * 3 + 4)
    off += 4          # reserved
    off += 8 + 2 + 2 + 2 + 2   # reserved, layer, alternate_group, volume, reserved
    if len(body) < off + 36 + 8:
        return None
    matrix = struct.unpack(">9i", body[off:off + 36])
    w, h = struct.unpack(">II", body[off + 36:off + 44])
    if not w or not h:
        return None          # pista sin dimensiones = no es video
    a, b = matrix[0] / 65536.0, matrix[1] / 65536.0
    # Signo negado para coincidir con av_display_rotation_get() de ffmpeg, que
    # es lo que reporta ffprobe: asi el numero del manifest significa lo mismo
    # que en cualquier herramienta de video.
    deg = round(-math.degrees(math.atan2(b, a))) % 360
    return deg if deg in (0, 90, 180, 270) else 0


def probe_video(path):
    """Metadata que hace falta para renderizar despues: fps, tamano, duracion."""
    import av
    info = {"duration": 0.0, "fps": None, "width": None, "height": None,
            "has_audio": False, "has_video": False, "rotation": 0}
    with av.open(path) as c:
        if c.duration:
            info["duration"] = float(c.duration) / 1_000_000.0
        if c.streams.video:
            v = c.streams.video[0]
            info["has_video"] = True
            rot = mov_rotation(path)
            info["rotation"] = rot
            # El manifest reporta el tamano COMO SE VE, no como esta guardado:
            # un vertical de celular es 3840x2160 en disco y 2160x3840 en pantalla.
            info["width"], info["height"] = ((v.height, v.width) if rot in (90, 270)
                                             else (v.width, v.height))
            info["stored_width"], info["stored_height"] = v.width, v.height
            try:
                info["fps"] = float(v.average_rate) if v.average_rate else None
            except (TypeError, ValueError):
                info["fps"] = None
        info["has_audio"] = bool(c.streams.audio)
    return info


# -------------------------------------------------------------- puntos de corte
def cut_points(video_path, words, min_gap=MIN_CUT_GAP):
    """
    Puntos donde el corte no se escucha: los silencios reales del audio.

    Se miden por energia sobre el PCM, NO por los huecos entre palabras: los
    tiempos que emite whisper.cpp son contiguos (una palabra termina justo
    donde arranca la siguiente), asi que ahi nunca hay hueco aunque la persona
    haya hecho una pausa larga.

    A cada silencio se le anota la palabra que lo precede, para poder ir del
    texto al corte sin buscar a mano.
    """
    from . import audio_pcm
    pcm = audio_pcm.decode_pcm16k(video_path)
    sil = audio_pcm.detect_silences(pcm, min_dur=min_gap)

    import bisect
    ends = [w["end"] for w in words]
    pts = []
    for s in sil:
        # Ultima palabra que TERMINO antes de que empiece el silencio.
        i = bisect.bisect_right(ends, s["from"] + 0.02) - 1
        pts.append({**s, "after_word": i if i >= 0 else None})
    return pts


def index_segments(segments, words):
    """Asocia a cada frase el rango de indices de palabra que cubre."""
    out = []
    wi = 0
    for si, seg in enumerate(segments):
        start, end = seg["start"], seg["end"]
        while wi < len(words) and words[wi]["end"] <= start + 1e-6:
            wi += 1
        w0 = wi
        j = wi
        while j < len(words) and words[j]["start"] < end - 1e-6:
            j += 1
        out.append({
            "i": si,
            "t0": round(start, 3),
            "t1": round(end, 3),
            "text": seg["text"],
            "w0": w0,
            "w1": max(w0, j - 1),
        })
        wi = j
    return out


# --------------------------------------------------------------------- frames
def _font(size=14):
    from PIL import ImageFont
    for p in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/System/Library/Fonts/Helvetica.ttc",
              "C:/Windows/Fonts/arialbd.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def apply_rotation(img, rotation):
    """Endereza un frame segun la rotacion declarada por el contenedor."""
    if not rotation:
        return img
    from PIL import Image
    op = {90: Image.Transpose.ROTATE_90,
          180: Image.Transpose.ROTATE_180,
          270: Image.Transpose.ROTATE_270}.get(rotation % 360)
    return img.transpose(op) if op else img


def extract_frames(path, times, rotation=None):
    """
    Devuelve [(t, PIL.Image)] abriendo el contenedor UNA sola vez, con los
    frames ya enderezados.

    media_meta.frame_at reabre el archivo en cada llamada, que para 50 frames
    es notablemente mas lento.
    """
    import av
    if rotation is None:
        rotation = mov_rotation(path)
    out = []
    with av.open(path) as c:
        if not c.streams.video:
            return out
        v = c.streams.video[0]
        v.thread_type = "AUTO"
        for t in times:
            try:
                c.seek(max(0, int(t * 1_000_000)), any_frame=False)
                for frame in c.decode(v):
                    out.append((t, apply_rotation(frame.to_image(), rotation)))
                    break
            except Exception:
                continue
    return out


def _cell_size(img):
    """
    Celda con la relacion de aspecto del video, a area constante.

    Con celda fija horizontal, un video vertical queda con bandas negras a los
    costados: ~68% de la imagen sin informacion, y ese vacio cuesta los mismos
    tokens que si tuviera contenido.
    """
    area = CELL_W * CELL_H
    aspect = (img.width / img.height) if img.height else 16 / 9
    w = max(80, int(round((area * aspect) ** 0.5)))
    h = max(80, int(round((area / aspect) ** 0.5)))
    return w, h


def contact_sheet(frames, cols=SHEET_COLS, rows=SHEET_ROWS):
    """
    Grilla de miniaturas con el timecode quemado en cada celda.

    La grilla se ajusta a la cantidad real de frames: una hoja 5x5 con 5 frames
    seria 80% negro, y ese vacio se paga en tokens igual que si tuviera imagen.
    """
    from PIL import Image, ImageDraw
    n = min(len(frames), cols * rows)
    if not n:
        return Image.new("RGB", (CELL_W, CELL_H), (24, 24, 24))
    cols = min(cols, n) or 1
    rows = (n + cols - 1) // cols
    cw, ch = _cell_size(frames[0][1])
    cell_h = ch + LABEL_H
    sheet = Image.new("RGB", (cols * cw, rows * cell_h), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    font = _font(15)
    for idx, (t, img) in enumerate(frames[:n]):
        x = (idx % cols) * cw
        y = (idx // cols) * cell_h
        thumb = img.copy()
        thumb.thumbnail((cw, ch))
        sheet.paste(thumb, (x + (cw - thumb.width) // 2,
                            y + LABEL_H + (ch - thumb.height) // 2))
        draw.text((x + 6, y + 4), fmt_ts(t, ms=True), fill=(255, 255, 255), font=font)
    return sheet


def frame_times(segments, max_frames=MAX_FRAMES):
    """
    Un frame por frase (el punto medio, que es donde la toma ya se estabilizo).
    Si hay mas frases que cupo, se submuestrea parejo en vez de recortar el
    final: importa cubrir todo el video, no los primeros N segundos.
    """
    mids = [(s["t0"] + s["t1"]) / 2 for s in segments]
    if len(mids) <= max_frames:
        return mids
    step = len(mids) / max_frames
    return [mids[int(i * step)] for i in range(max_frames)]


def save_frame(video_path, seconds, out_path, max_width=1280):
    """Extrae un frame suelto a resolucion util. Devuelve la ruta o None."""
    got = extract_frames(video_path, [float(seconds)])
    if not got:
        return None
    img = got[0][1]
    if img.width > max_width:
        img = img.resize((max_width, int(img.height * max_width / img.width)))
    img.save(out_path, quality=88)
    return out_path


# ------------------------------------------------------------------- paquete
def build_package(video_path, result, out_dir, title=None, meta=None,
                  max_frames=MAX_FRAMES, log_cb=None):
    """
    Escribe el paquete completo y devuelve su ruta.

    `result` es el dict del transcriber, y DEBE traer 'words' (transcribir con
    word_timestamps=True); sin eso no hay indice por palabra y el paquete
    pierde su razon de ser.
    """
    def log(m):
        if log_cb:
            log_cb(m)

    # Dos fallas distintas que no hay que confundir: que falte la clave es un
    # error de quien llama; que venga vacia es que el audio no tiene habla, y
    # mandar a revisar word_timestamps en ese caso hace perder el tiempo.
    if "words" not in result:
        raise RuntimeError(
            "El resultado no trae indice por palabra. Transcribe con "
            "word_timestamps=True antes de exportar el paquete.")
    words = result["words"]
    if not words:
        raise RuntimeError(
            "No se detecto habla en el audio, asi que no hay nada que indexar. "
            "Verifica que la fuente tenga voz y que el idioma seleccionado sea "
            "el correcto.")

    title = title or os.path.splitext(os.path.basename(video_path))[0]
    pkg = os.path.join(out_dir, slugify(title) + "-paquete")
    frames_dir = os.path.join(pkg, "frames")
    os.makedirs(frames_dir, exist_ok=True)

    vinfo = probe_video(video_path)
    duration = result.get("duration") or vinfo["duration"]

    wlist = [{"i": i, "t0": round(w["start"], 3), "t1": round(w["end"], 3), "w": w["text"]}
             for i, w in enumerate(words)]
    segs = index_segments(result.get("segments") or [], words)
    cuts = cut_points(video_path, words) if vinfo["has_audio"] else []
    log(f"{len(wlist)} palabras, {len(segs)} frases, {len(cuts)} puntos de corte seguros.")

    # --- hojas de contacto ---
    sheets = []
    if vinfo["has_video"]:
        times = frame_times(segs, max_frames)
        if vinfo.get("rotation"):
            log(f"El video declara {vinfo['rotation']}° de rotacion; "
                f"los frames se enderezan.")
        log(f"Extrayendo {len(times)} frames...")
        got = extract_frames(video_path, times, rotation=vinfo.get("rotation", 0))
        per = SHEET_COLS * SHEET_ROWS
        for n in range(0, len(got), per):
            sheet = contact_sheet(got[n:n + per])
            name = f"contact-{n // per + 1:02d}.jpg"
            sheet.save(os.path.join(frames_dir, name), quality=85)
            sheets.append({
                "file": f"frames/{name}",
                "from": round(got[n][0], 3),
                "to": round(got[min(n + per, len(got)) - 1][0], 3),
                "count": len(got[n:n + per]),
            })
        log(f"{len(sheets)} hoja(s) de contacto.")
    else:
        log("La fuente no tiene pista de video: el paquete va sin frames.")

    manifest = {
        "title": title,
        "source": os.path.abspath(video_path),
        "duration": round(duration, 3),
        "fps": vinfo["fps"],
        "width": vinfo["width"],          # como SE VE
        "height": vinfo["height"],
        "stored_width": vinfo.get("stored_width"),   # como esta guardado
        "stored_height": vinfo.get("stored_height"),
        "rotation": vinfo.get("rotation", 0),
        "has_video": vinfo["has_video"],
        "has_audio": vinfo["has_audio"],
        "language": result.get("language"),
        "translated_to": result.get("translated_to"),
        "counts": {"words": len(wlist), "segments": len(segs), "cuts": len(cuts)},
        "contact_sheets": sheets,
        "files": {
            "words": "words.json",
            "segments": "segments.json",
            "cuts": "cuts.json",
            "transcript": "transcript.txt",
        },
        "extra": meta or {},
    }

    _dump(os.path.join(pkg, "manifest.json"), manifest)
    _dump(os.path.join(pkg, "words.json"), wlist)
    _dump(os.path.join(pkg, "segments.json"), segs)
    _dump(os.path.join(pkg, "cuts.json"), cuts)

    with open(os.path.join(pkg, "transcript.txt"), "w", encoding="utf-8") as f:
        for s in segs:
            f.write(f"[{fmt_ts(s['t0'])}] {s['text']}\n")

    with open(os.path.join(pkg, "README.md"), "w", encoding="utf-8") as f:
        f.write(_readme(manifest))

    log(f"Paquete listo: {pkg}")
    return pkg


def _dump(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def _readme(m):
    sheets = "\n".join(
        f"- `{s['file']}` — {fmt_ts(s['from'])} a {fmt_ts(s['to'])} ({s['count']} momentos)"
        for s in m["contact_sheets"]) or "- (sin frames: la fuente no tiene video)"
    return f"""# Paquete de video — {m['title']}

Datos ya procesados de un video, para editarlo sin tener que verlo.

- **Fuente**: `{m['source']}`
- **Duracion**: {m['duration']}s · **fps**: {m['fps']} · **{m['width']}x{m['height']}** (como se ve)
- **Rotacion del contenedor**: {m['rotation']}° (ya aplicada a los frames y al render)
- **Idioma**: {m['language']}
- {m['counts']['words']} palabras · {m['counts']['segments']} frases · {m['counts']['cuts']} cortes seguros

## Archivos

| Archivo | Contenido |
|---|---|
| `words.json` | `[{{i, t0, t1, w}}]` — cada palabra con su entrada y salida en segundos |
| `segments.json` | `[{{i, t0, t1, text, w0, w1}}]` — frases; `w0`/`w1` son indices dentro de `words.json` |
| `cuts.json` | `[{{t, gap, from, to, after_word}}]` — silencios reales del audio; `after_word` indexa `words.json` |
| `transcript.txt` | texto plano con `[mm:ss]` por frase, para leer rapido |
| `manifest.json` | esta metadata en JSON |

## Frames

{sheets}

Cada hoja de contacto es una grilla de miniaturas con el timecode quemado
arriba a la izquierda de cada celda. Miralas primero: te dan el arco visual
completo del video por el precio de una imagen.

Si necesitas ver un instante en detalle, pedi el frame completo:

```bash
python -m core.video_index frame <este-paquete> 123.4
```

Queda en `frames/t000123.400.jpg`. **No extraigas frames en masa**: cada uno
cuesta ~1000 tokens, y una hoja de contacto te da 25 momentos por ~1500.

## Como cortar sin que suene mal

Los tiempos de Whisper tienen **±100-200 ms de error**. Si cortas exactamente
en `t0` de una palabra te comes el primer fonema. Usa `cuts.json`: son
silencios medidos sobre el audio (no huecos entre palabras, que whisper.cpp no
deja), y su campo `t` es el punto medio del silencio, que es donde el corte no
se escucha.

El corte tambien se cuantiza al frame mas cercano: a {m['fps'] or 30:.0f} fps
eso son ~{1000 / (m['fps'] or 30):.0f} ms. Es menor que el error de Whisper,
asi que no cambia nada practico, pero explica por que la duracion final puede
diferir en unas centesimas de la suma de los tramos.

## Como se aplica una edicion

Escribi un JSON con los tramos que se CONSERVAN (todo lo demas se descarta):

```json
{{
  "keep": [
    {{"start": 0.0, "end": 12.4}},
    {{"start": 15.2, "end": 30.0}}
  ]
}}
```

Y renderizalo:

```bash
python -m core.video_render <este-paquete> edits.json salida.mp4
```

Cualquier edicion por texto (sacar muletillas, sacar silencios, armar un short)
se reduce a esa lista de tramos conservados.
"""


# ----------------------------------------------------------------------- CLI
def _cli(argv):
    if len(argv) >= 4 and argv[1] == "frame":
        pkg, t = argv[2], float(argv[3])
        with open(os.path.join(pkg, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        out = os.path.join(pkg, "frames", f"t{t:010.3f}.jpg")
        if save_frame(m["source"], t, out):
            print(out)
            return 0
        print("No se pudo extraer el frame.", file=sys.stderr)
        return 1
    print(__doc__.strip().splitlines()[0])
    print("\nUso:  python -m core.video_index frame <paquete> <segundos>")
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
