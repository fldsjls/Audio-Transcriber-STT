"""
Lote de videos: procesa varios clips y ademas descubre cuales van juntos.

Cuando alguien graba "un video" en el celular termina con varios archivos
sueltos: tomas de la misma frase, planos distintos de la misma escena, y cosas
de otro dia mezcladas en la misma carpeta. El agente que va a editar necesita
saber que es que, y el nombre del archivo no se lo dice.

Se agrupa con señales que ya estan en los archivos, sin modelos extra:

  sesion  = misma camara + misma ubicacion + grabados cerca en el tiempo
  retoma  = dentro de una sesion, dos clips que dicen casi lo mismo

La segunda es la que de verdad delata una retoma: dos intentos de la misma
linea tienen transcripciones casi identicas, aunque duren distinto.
"""
import difflib
import json
import math
import os
import re
import unicodedata
from datetime import datetime, timezone

from . import video_index

# Umbrales de agrupamiento. Son deliberadamente generosos: agrupar de mas es
# facil de corregir mirando, agrupar de menos hace perder el material.
MAX_SESSION_GAP_MIN = 45     # minutos entre clips consecutivos
MAX_SESSION_DIST_M = 200     # metros entre ubicaciones GPS
MIN_RETAKE_RATIO = 0.55      # similitud de transcripcion para considerar retoma

_ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


# ------------------------------------------------------------------ captura
def probe_capture(path):
    """Metadata de captura: cuando, con que y donde. Todo best-effort."""
    import av
    out = {"created_at": None, "make": None, "model": None, "gps": None}
    try:
        with av.open(path) as c:
            md = dict(c.metadata)
    except Exception:
        md = {}

    for key in ("com.apple.quicktime.creationdate", "creation_time"):
        if md.get(key):
            out["created_at"] = _parse_time(md[key])
            if out["created_at"]:
                break
    out["make"] = md.get("com.apple.quicktime.make")
    out["model"] = md.get("com.apple.quicktime.model")
    loc = md.get("com.apple.quicktime.location.ISO6709")
    if loc:
        m = _ISO6709.match(loc)
        if m:
            out["gps"] = (float(m.group(1)), float(m.group(2)))

    if out["created_at"] is None:
        # Sin metadata de captura, la fecha del archivo es lo unico que queda.
        try:
            out["created_at"] = datetime.fromtimestamp(os.stat(path).st_mtime,
                                                       tz=timezone.utc)
        except OSError:
            pass
    return out


def _parse_time(value):
    v = (value or "").strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            dt = datetime.fromisoformat(v) if fmt is None else datetime.strptime(v, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


def _distance_m(a, b):
    """Distancia aproximada en metros. A escala de una locacion, alcanza."""
    if not a or not b:
        return None
    lat = math.radians((a[0] + b[0]) / 2)
    dx = math.radians(b[1] - a[1]) * math.cos(lat) * 6371000
    dy = math.radians(b[0] - a[0]) * 6371000
    return math.hypot(dx, dy)


# ---------------------------------------------------------------- agrupado
def _model(c):
    return (c.get("capture") or {}).get("model")


def _format(c):
    """Formato de grabacion: resolucion guardada + fps redondeado."""
    fps = c.get("fps")
    return (c.get("stored_width"), c.get("stored_height"),
            round(fps, 1) if fps else None)


def group_sessions(clips, max_gap_min=MAX_SESSION_GAP_MIN,
                   max_dist_m=MAX_SESSION_DIST_M):
    """
    Asigna un numero de sesion a cada clip, en orden cronologico.

    Corta solo por señales de que es OTRA grabacion: cambio de aparato,
    distancia geografica, o demasiado tiempo entre clips.

    La resolucion NO corta. Antes si lo hacia, y en una grabacion real de 5
    clips del mismo celular, en el mismo lugar, dentro de 33 minutos, un solo
    clip filmado en 2.8K en vez de 4K parti la sesion en tres. Cambiar de
    calidad a mitad de una grabacion es normal; irse a otro lado no.
    """
    ordered = sorted(clips, key=lambda c: c.get("created_at") or "")
    session = 0
    prev = None
    for c in ordered:
        if prev is not None:
            ma, mb = _model(prev), _model(c)
            corta = bool(ma and mb and ma != mb)   # sin metadata no se rompe

            t0, t1 = prev.get("created_at"), c.get("created_at")
            if t0 and t1:
                gap = (_parse_time(t1) - _parse_time(t0)).total_seconds() / 60
                if gap > max_gap_min:
                    corta = True

            d = _distance_m(prev.get("gps"), c.get("gps"))
            if d is not None and d > max_dist_m:
                corta = True

            if corta:
                session += 1
        c["session"] = session
        prev = c
    return ordered


def format_notes(clips):
    """
    Avisos por sesion cuando los clips no comparten formato.

    No rompe la sesion, pero el agente necesita saberlo: el render normaliza
    todo al formato del PRIMER tramo, asi que mezclar 4K con 2.8K cambia el
    resultado segun con cual arranques.
    """
    notas = []
    por_sesion = {}
    for c in clips:
        por_sesion.setdefault(c.get("session", 0), []).append(c)
    for s, items in sorted(por_sesion.items()):
        formatos = {_format(c) for c in items}
        if len(formatos) > 1:
            detalle = ", ".join(
                f"{c['id']} ({c['width']}x{c['height']})" for c in items)
            notas.append({"session": s, "clips": [c["id"] for c in items],
                          "aviso": f"formatos distintos en la misma sesion: {detalle}"})
    return notas


def _norm(text):
    """Texto comparable: sin acentos, sin puntuacion, en minusculas."""
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"[^\w\s]", " ", t).split()


def similarity(a, b):
    """0..1 entre dos transcripciones, por palabras."""
    ta, tb = _norm(a), _norm(b)
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb).ratio()


def find_retakes(clips, min_ratio=MIN_RETAKE_RATIO):
    """
    Agrupa, dentro de cada sesion, los clips que dicen casi lo mismo.

    Devuelve [{'session': n, 'clips': [ids], 'similitud': x}]. Un grupo de mas
    de un clip es, casi seguro, varios intentos de la misma linea.
    """
    grupos = []
    por_sesion = {}
    for c in clips:
        por_sesion.setdefault(c.get("session", 0), []).append(c)

    for s, items in sorted(por_sesion.items()):
        pendientes = list(items)
        while pendientes:
            base = pendientes.pop(0)
            grupo = [base]
            ratios = []
            resto = []
            for other in pendientes:
                r = similarity(base.get("text", ""), other.get("text", ""))
                if r >= min_ratio:
                    grupo.append(other)
                    ratios.append(r)
                else:
                    resto.append(other)
            pendientes = resto
            if len(grupo) > 1:
                grupos.append({
                    "session": s,
                    "clips": [g["id"] for g in grupo],
                    "similitud": round(sum(ratios) / len(ratios), 3),
                    "texto": base.get("text", "")[:160],
                })
    return grupos


# ------------------------------------------------------------------- lote
def build_batch(entries, out_dir, title="lote", log_cb=None, cancel_check=None):
    """
    Construye un paquete por clip y ademas el indice del lote.

    `entries` es [{path, result, title}] ya transcrito (con word_timestamps).
    Los clips que fallen se anotan en el indice en vez de tumbar el lote: en
    una cola de 20 videos, uno malo no puede costar los otros 19.
    """
    def log(m):
        if log_cb:
            log_cb(m)

    root = os.path.join(out_dir, video_index.slugify(title) + "-lote")
    os.makedirs(root, exist_ok=True)

    clips, fallidos = [], []
    for n, e in enumerate(entries, 1):
        if cancel_check and cancel_check():
            raise RuntimeError("Cancelado.")
        name = os.path.basename(e["path"])
        log(f"[{n}/{len(entries)}] {name}")
        try:
            pkg = video_index.build_package(
                e["path"], e["result"], root,
                title=e.get("title") or os.path.splitext(name)[0],
                log_cb=lambda m: log("    " + m))
            with open(os.path.join(pkg, "manifest.json"), encoding="utf-8") as f:
                m = json.load(f)
            cap = probe_capture(e["path"])
            clips.append({
                "id": os.path.basename(pkg),
                "package": os.path.basename(pkg),
                "title": m["title"],
                "source": m["source"],
                "duration": m["duration"],
                "fps": m["fps"],
                "width": m["width"], "height": m["height"],
                "stored_width": m.get("stored_width"),
                "stored_height": m.get("stored_height"),
                "rotation": m.get("rotation", 0),
                "has_audio": m.get("has_audio", True),
                "language": m.get("language"),
                "created_at": cap["created_at"].isoformat() if cap["created_at"] else None,
                "gps": cap["gps"],
                "capture": {"make": cap["make"], "model": cap["model"]},
                "words": m["counts"]["words"],
                "text": (e["result"].get("text") or "")[:600],
            })
        except Exception as ex:
            log(f"    FALLO: {ex}")
            fallidos.append({"file": name, "error": str(ex)})

    # Los clips quedan en orden CRONOLOGICO, no en el orden en que se
    # eligieron: el numero de archivo no siempre sigue al de grabacion, y para
    # editar importa el orden real de la toma.
    if clips:
        clips = group_sessions(clips)
    retakes = find_retakes(clips) if clips else []
    notas = format_notes(clips) if clips else []
    sesiones = sorted({c["session"] for c in clips}) if clips else []
    log(f"{len(clips)} clip(s) en {len(sesiones)} sesion(es); "
        f"{len(retakes)} grupo(s) de retomas.")
    for n in notas:
        log(f"  Aviso sesion {n['session']}: {n['aviso']}")

    index = {
        "title": title,
        "clips": clips,
        "notes": notas,
        "sessions": [
            {"session": s,
             "clips": [c["id"] for c in clips if c["session"] == s],
             "duration": round(sum(c["duration"] for c in clips if c["session"] == s), 3)}
            for s in sesiones
        ],
        "retakes": retakes,
        "failed": fallidos,
        "total_duration": round(sum(c["duration"] for c in clips), 3),
    }
    with open(os.path.join(root, "lote.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    with open(os.path.join(root, "README.md"), "w", encoding="utf-8") as f:
        f.write(_readme(index))
    log(f"Lote listo: {root}")
    return root


def reindex(lote_dir, log_cb=None):
    """
    Recalcula sesiones, retomas y avisos de un lote ya generado.

    El agrupamiento es puro calculo sobre el indice, asi que corregirlo no
    justifica volver a transcribir todo. Reescribe lote.json y README.md.
    """
    def log(m):
        if log_cb:
            log_cb(m)

    path = os.path.join(lote_dir, "lote.json")
    with open(path, encoding="utf-8") as f:
        idx = json.load(f)

    clips = group_sessions(idx["clips"])
    idx["clips"] = clips
    idx["retakes"] = find_retakes(clips)
    idx["notes"] = format_notes(clips)
    idx["sessions"] = [
        {"session": s,
         "clips": [c["id"] for c in clips if c["session"] == s],
         "duration": round(sum(c["duration"] for c in clips if c["session"] == s), 3)}
        for s in sorted({c["session"] for c in clips})
    ]

    with open(path, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    with open(os.path.join(lote_dir, "README.md"), "w", encoding="utf-8") as f:
        f.write(_readme(idx))
    log(f"Reindexado: {len(clips)} clip(s) en {len(idx['sessions'])} sesion(es), "
        f"{len(idx['retakes'])} grupo(s) de retomas.")
    return idx


def _readme(idx):
    filas = "\n".join(
        f"| `{c['id']}` | {video_index.fmt_ts(c['duration'])} | {c['width']}x{c['height']} "
        f"| {c['session']} | {(c['created_at'] or '')[:19]} | {c['text'][:60]}… |"
        for c in idx["clips"]) or "| — | | | | | |"

    if idx["retakes"]:
        ret = "\n".join(
            f"- **Sesion {g['session']}**, similitud {g['similitud']:.0%}: "
            f"{', '.join('`' + c + '`' for c in g['clips'])}\n"
            f"  > {g['texto']}…"
            for g in idx["retakes"])
        ret_nota = ("Estos clips dicen casi lo mismo: son intentos de la misma linea. "
                    "Elegi uno y descarta el resto, salvo que quieras el efecto.")
    else:
        ret = "- (ninguno: ningun par de clips dice lo mismo)"
        ret_nota = ""

    fail = "\n".join(f"- `{f['file']}`: {f['error']}" for f in idx["failed"])
    fail = f"\n## Clips que fallaron\n\n{fail}\n" if idx["failed"] else ""

    notas = idx.get("notes") or []
    notas_md = ""
    if notas:
        cuerpo = "\n".join(f"- Sesion {n['session']}: {n['aviso']}" for n in notas)
        notas_md = (f"\n## Avisos de formato\n\n{cuerpo}\n\n"
                    f"El render normaliza todo al formato del PRIMER tramo de la "
                    f"edicion, asi que con cual arrancas cambia el resultado.\n")

    return f"""# Lote — {idx['title']}

{len(idx['clips'])} clip(s), {video_index.fmt_ts(idx['total_duration'])} en total,
agrupados en {len(idx['sessions'])} sesion(es).

Cada clip tiene su propio paquete completo (ver el `README.md` de adentro).
`lote.json` tiene el indice con toda la metadata.

## Clips

En orden de GRABACION, que no siempre coincide con el numero del archivo.

| id | duracion | tamaño | sesion | grabado | dice |
|---|---|---|---|---|---|
{filas}

## Sesiones

Una **sesion** agrupa clips grabados con el mismo aparato, en el mismo lugar y
cerca en el tiempo. Clips de sesiones distintas casi seguro no van en el mismo
video.

## Retomas detectadas

{ret}

{ret_nota}
{notas_md}
## Editar entre varios clips

Cada tramo puede indicar de que clip sale. Sin `clip`, se usa el primero:

```json
{{
  "keep": [
    {{"clip": "toma-1-paquete", "start": 0.0,  "end": 4.2}},
    {{"clip": "toma-3-paquete", "start": 1.5,  "end": 6.0}}
  ]
}}
```

```bash
python -m core.video_render <este-lote> edits.json final.mp4
```

Si los clips tienen distinta resolucion o fps, el render los normaliza al
formato del primer tramo antes de concatenar.
{fail}"""


def _cli(argv):
    if len(argv) >= 3 and argv[1] == "reindex":
        reindex(argv[2], log_cb=lambda m: print(m))
        return 0
    print("Uso:  python -m core.video_batch reindex <carpeta-del-lote>")
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv))
