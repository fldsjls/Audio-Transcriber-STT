"""
Aplica un JSON de ediciones sobre el video original, con ffmpeg.

El formato es a proposito de una sola primitiva: la lista de tramos que se
CONSERVAN. Sacar muletillas, sacar silencios, armar un short o reordenar el
discurso se reducen todos a eso, asi que el agente no tiene que aprender un
lenguaje de edicion.

    {"keep": [{"start": 0.0, "end": 12.4}, {"start": 15.2, "end": 30.0}]}

Los tramos se aplican EN EL ORDEN DADO, asi que tambien sirven para reordenar.

Se reencodifica en vez de copiar streams: copiando, ffmpeg solo puede cortar en
keyframes (cada 2-10 s), y una edicion por palabra necesita precision de frame.
"""
import json
import os
import subprocess
import sys

from .ffmpeg_utils import get_ffmpeg_path

# Fundido corto en cada empalme: evita el 'click' al pegar dos tramos de audio
# que no arrancan en cero.
JOIN_FADE = 0.015
MAX_SEGMENTS = 400   # mas alla de esto el filter_complex se vuelve impracticable
MIN_RANGE = 0.04     # ~1 frame a 24 fps: menos que esto no produce video


def load_edits(path):
    """
    Lee el JSON de ediciones. Devuelve [(start, end, clip_or_None)].

    'clip' es opcional y solo tiene sentido en un lote: nombra de que paquete
    sale el tramo. Sin el, se usa la unica fuente disponible.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    keep = data.get("keep") if isinstance(data, dict) else data
    if not keep:
        raise ValueError("El JSON de ediciones no tiene tramos en 'keep'.")
    ranges = []
    for i, r in enumerate(keep):
        try:
            a, b = float(r["start"]), float(r["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Tramo {i} invalido: se esperaba {{start, end}}, llego {r!r}")
        if b <= a:
            raise ValueError(f"Tramo {i} vacio o invertido: start={a} end={b}")
        ranges.append((a, b, r.get("clip") or r.get("source")))
    return ranges


# Al usar filter_complex, ffmpeg NO auto-rota: descarta la matriz de rotacion
# del contenedor y saca el video acostado, sin avisar. Hay que hornear el giro
# en los pixeles. La convencion de 'rotation' es la de ffprobe.
_TRANSPOSE = {90: "transpose=2", 180: "hflip,vflip", 270: "transpose=1"}


def build_filter(ranges, has_audio=True, fade=JOIN_FADE, rotation=0):
    """Arma el filter_complex de trim + concat para los tramos conservados."""
    rot = _TRANSPOSE.get(rotation % 360 if rotation else 0, "")
    rot = "," + rot if rot else ""
    parts = []
    labels = []
    for i, (a, b) in enumerate(ranges):
        parts.append(
            f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS{rot}[v{i}]")
        if has_audio:
            dur = b - a
            f = min(fade, dur / 4) if dur > 0 else 0
            af = (f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS")
            if f > 0:
                af += (f",afade=t=in:st=0:d={f:.3f}"
                       f",afade=t=out:st={max(0, dur - f):.3f}:d={f:.3f}")
            parts.append(af + f"[a{i}]")
            labels.append(f"[v{i}][a{i}]")
        else:
            labels.append(f"[v{i}]")

    n = len(ranges)
    if has_audio:
        parts.append("".join(labels) + f"concat=n={n}:v=1:a=1[vout][aout]")
    else:
        parts.append("".join(labels) + f"concat=n={n}:v=1:a=0[vout]")
    return ";".join(parts)


def validate_ranges(ranges, duration, log=lambda _m: None):
    """
    Contrasta los tramos contra la duracion real. Devuelve los tramos usables.

    Sin esto ffmpeg no protesta: un tramo entero fuera del video simplemente no
    aporta nada y el render sale mas corto de lo pedido, sin un solo aviso. Un
    agente lo leeria como que su edicion salio bien.
    """
    if not duration:
        return list(ranges)

    out, fuera, recortados, minimos = [], [], [], []
    for a, b in ranges:
        if a >= duration:
            fuera.append((a, b))
            continue
        if b > duration:
            recortados.append((b, duration))
            b = duration
        # Un tramo mas corto que un frame no produce video y hace fallar a
        # ffmpeg con un error que no dice nada.
        if b - a < MIN_RANGE:
            minimos.append((a, b))
            continue
        out.append((a, b))

    if fuera:
        detalle = ", ".join(f"{a:.2f}-{b:.2f}s" for a, b in fuera[:5])
        raise ValueError(
            f"{len(fuera)} tramo(s) empiezan despues del final del video "
            f"({duration:.2f}s): {detalle}. "
            f"Corrige la lista en vez de renderizar una salida incompleta.")
    for b, d in recortados:
        log(f"Aviso: un tramo terminaba en {b:.2f}s y el video dura {d:.2f}s; se recorto.")
    for a, b in minimos:
        log(f"Aviso: se descarto un tramo de {b - a:.3f}s "
            f"(minimo {MIN_RANGE}s, no alcanza para un frame).")
    if not out:
        raise ValueError(
            f"No queda ningun tramo utilizable: todos caian fuera del video "
            f"({duration:.2f}s) o eran mas cortos que {MIN_RANGE}s.")
    return out


def render(source, ranges, out_path, has_audio=True, crf=18, preset="medium",
           log_cb=None, progress_cb=None, rotation=0, duration=None):
    """Renderiza los tramos conservados a `out_path`. Devuelve la ruta."""
    def log(m):
        if log_cb:
            log_cb(m)

    if not os.path.isfile(source):
        raise RuntimeError(
            f"No se encuentra el video original:\n  {source}\n"
            f"El paquete guarda la ruta absoluta: si moviste o renombraste el "
            f"archivo, actualiza 'source' en manifest.json.")

    ranges = validate_ranges(ranges, duration, log)
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg no esta disponible y hace falta para renderizar.\n"
            "  macOS:   brew install ffmpeg\n"
            "  Windows: winget install ffmpeg")

    if len(ranges) > MAX_SEGMENTS:
        raise RuntimeError(
            f"{len(ranges)} tramos supera el maximo de {MAX_SEGMENTS}. "
            f"Agrupa los tramos contiguos antes de renderizar.")

    total = sum(b - a for a, b in ranges)
    log(f"Renderizando {len(ranges)} tramo(s), {total:.1f}s de salida...")
    if rotation:
        log(f"Aplicando rotacion de {rotation}° del contenedor.")

    cmd = [ffmpeg, "-y", "-noautorotate", "-i", source,
           "-filter_complex", build_filter(ranges, has_audio, rotation=rotation),
           "-map", "[vout]"]
    if has_audio:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-c:v", "libx264", "-crf", str(crf), "-preset", preset,
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path]

    creationflags = 0x08000000 if os.name == "nt" else 0
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          creationflags=creationflags)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg fallo:\n{proc.stderr[-1500:]}")
    log(f"Listo: {out_path}")
    return out_path


def render_package(pkg_dir, edits_path, out_path, log_cb=None):
    """Renderiza usando el manifest del paquete para saber fuente y audio."""
    with open(os.path.join(pkg_dir, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    ranges = [(a, b) for a, b, _clip in load_edits(edits_path)]
    return render(m["source"], ranges, out_path,
                  has_audio=m.get("has_audio", True),
                  rotation=m.get("rotation", 0),
                  duration=m.get("duration"), log_cb=log_cb)


# ---------------------------------------------------------------- multi-clip
def render_batch(lote_dir, edits_path, out_path, crf=18, preset="medium",
                 log_cb=None):
    """
    Renderiza una edicion que salta entre varios clips de un lote.

    Los clips pueden diferir en resolucion, fps y rotacion, y concat exige que
    todo entre con el mismo formato: cada tramo se endereza, se escala al
    tamano del PRIMER tramo (con barras si hace falta, sin deformar) y se fija
    a un fps y un sample rate comunes.
    """
    def log(m):
        if log_cb:
            log_cb(m)

    with open(os.path.join(lote_dir, "lote.json"), encoding="utf-8") as f:
        lote = json.load(f)
    by_id = {c["id"]: c for c in lote["clips"]}
    if not by_id:
        raise RuntimeError("El lote no tiene clips.")

    entries = load_edits(edits_path)
    default_id = lote["clips"][0]["id"]

    plan = []
    for i, (a, b, clip_id) in enumerate(entries):
        cid = clip_id or default_id
        if cid not in by_id:
            raise ValueError(
                f"Tramo {i}: el clip '{cid}' no esta en el lote.\n"
                f"Disponibles: {', '.join(sorted(by_id))}")
        c = by_id[cid]
        ok = validate_ranges([(a, b)], c["duration"], log)
        if ok:
            plan.append((c, ok[0][0], ok[0][1]))
    if not plan:
        raise ValueError("No queda ningun tramo utilizable.")
    if len(plan) > MAX_SEGMENTS:
        raise RuntimeError(f"{len(plan)} tramos supera el maximo de {MAX_SEGMENTS}.")

    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("ffmpeg no esta disponible y hace falta para renderizar.")
    for c, _a, _b in plan:
        if not os.path.isfile(c["source"]):
            raise RuntimeError(f"No se encuentra el video de '{c['id']}':\n  {c['source']}")

    # Formato de salida = el del primer tramo (ya en orientacion de pantalla).
    tw, th = plan[0][0]["width"], plan[0][0]["height"]
    fps = plan[0][0]["fps"] or 30
    con_audio = all(c["has_audio"] for c, _a, _b in plan)
    if not con_audio:
        log("Aviso: algun clip no tiene audio; la salida va sin pista de audio.")

    # Un input por clip usado (no por tramo): ffmpeg reusa el mismo decoder.
    used = []
    idx_of = {}
    for c, _a, _b in plan:
        if c["id"] not in idx_of:
            idx_of[c["id"]] = len(used)
            used.append(c)

    parts, labels = [], []
    for n, (c, a, b) in enumerate(plan):
        src = idx_of[c["id"]]
        rot = _TRANSPOSE.get((c.get("rotation") or 0) % 360, "")
        rot = rot + "," if rot else ""
        parts.append(
            f"[{src}:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS,{rot}"
            f"scale={tw}:{th}:force_original_aspect_ratio=decrease,"
            f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,fps={fps:.4f}[v{n}]")
        if con_audio:
            dur = b - a
            f = min(JOIN_FADE, dur / 4) if dur > 0 else 0
            af = (f"[{src}:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
                  f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo")
            if f > 0:
                af += (f",afade=t=in:st=0:d={f:.3f}"
                       f",afade=t=out:st={max(0, dur - f):.3f}:d={f:.3f}")
            parts.append(af + f"[a{n}]")
            labels.append(f"[v{n}][a{n}]")
        else:
            labels.append(f"[v{n}]")

    n = len(plan)
    if con_audio:
        parts.append("".join(labels) + f"concat=n={n}:v=1:a=1[vout][aout]")
    else:
        parts.append("".join(labels) + f"concat=n={n}:v=1:a=0[vout]")

    total = sum(b - a for _c, a, b in plan)
    log(f"Renderizando {n} tramo(s) de {len(used)} clip(s), {total:.1f}s, "
        f"a {tw}x{th} @ {fps:.2f}fps...")

    # -noautorotate es una opcion POR INPUT: puesta una sola vez solo afecta al
    # primer -i, y los demas entran ya rotados por ffmpeg. Sumado al transpose
    # propio, el clip termina girado 180° — correcto en duracion, mal en imagen.
    cmd = [ffmpeg, "-y"]
    for c in used:
        cmd += ["-noautorotate", "-i", c["source"]]
    cmd += ["-filter_complex", ";".join(parts), "-map", "[vout]"]
    if con_audio:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-c:v", "libx264", "-crf", str(crf), "-preset", preset,
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path]

    creationflags = 0x08000000 if os.name == "nt" else 0
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          creationflags=creationflags)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg fallo:\n{proc.stderr[-1500:]}")
    log(f"Listo: {out_path}")
    return out_path


def _cli(argv):
    if len(argv) < 4:
        print("Uso:  python -m core.video_render <paquete-o-lote> <edits.json> <salida.mp4>")
        return 2
    target = argv[1]
    try:
        if os.path.isfile(os.path.join(target, "lote.json")):
            render_batch(target, argv[2], argv[3], log_cb=lambda m: print(m))
        else:
            render_package(target, argv[2], argv[3], log_cb=lambda m: print(m))
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
