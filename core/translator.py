"""
Traduccion de transcripciones y resumenes con las CLIs headless (claude/codex/opencode).

Whisper solo sabe traducir HACIA INGLES (tarea 'translate' del propio modelo, que
se activa en core/transcriber.py). Para cualquier otro idioma de destino se
traduce despues, aqui, reusando el mismo motor que genera los resumenes.

El problema real no es traducir: es no perder la alineacion con los timestamps.
Por eso las lineas van numeradas y se exige la misma cantidad de vuelta; lo que
no se pueda emparejar conserva el texto original en vez de correrse una linea.
"""
import re

from .summarizer import run_cli, _fmt_ts

# Nombre legible para el prompt (el codigo ISO solo no siempre se interpreta bien).
LANG_NAMES = {
    "es": "espanol", "en": "ingles", "pt": "portugues", "fr": "frances",
    "de": "aleman", "it": "italiano", "ja": "japones", "zh": "chino",
    "ru": "ruso", "ca": "catalan",
}

_LINE_RE = re.compile(r"^\s*(\d+)\s*\|(.*)$")

# Lotes chicos: si el modelo se desalinea, se pierde poco y se puede reintentar barato.
_BATCH_LINES = 40
_BATCH_WORDS = 900

_PROMPT = """Traduce al {idioma} las lineas numeradas de abajo.

REGLAS OBLIGATORIAS:
- Devuelve EXACTAMENTE {n} lineas, ni una mas ni una menos.
- Formato de cada linea: NUMERO|traduccion
- Conserva el MISMO numero que tenia la linea original.
- NO unas dos lineas en una, NO partas una linea en dos. Cada linea de entrada
  produce una linea de salida, aunque quede cortada a la mitad de una frase:
  esas lineas son subtitulos y su duracion ya esta fijada.
- Conserva nombres propios, cifras, unidades y terminos tecnicos.
- NO agregues encabezados, comentarios, ni explicaciones. Solo las lineas.

LINEAS:
{lineas}"""

_MD_PROMPT = """Traduce al {idioma} el siguiente documento Markdown.

REGLAS OBLIGATORIAS:
- Conserva EXACTAMENTE la estructura Markdown: encabezados (#, ##, ###), vinetas,
  listas numeradas, negritas (**...**) y saltos de linea.
- Conserva los timestamps entre corchetes [mm:ss] tal cual, sin traducir ni mover.
- Conserva nombres propios, cifras y unidades.
- NO agregues comentarios ni explicaciones: devuelve solo el documento traducido.

DOCUMENTO:
{texto}"""


def lang_name(code):
    return LANG_NAMES.get(code, code)


def _batches(segments):
    """Agrupa segmentos en lotes por cantidad de lineas y de palabras."""
    batch, words = [], 0
    for i, seg in enumerate(segments):
        w = len((seg.get("text") or "").split())
        if batch and (len(batch) >= _BATCH_LINES or words + w > _BATCH_WORDS):
            yield batch
            batch, words = [], 0
        batch.append((i, seg))
        words += w
    if batch:
        yield batch


def _parse(out, expected_idx):
    """
    Convierte la respuesta en {indice_global: texto}. Solo acepta numeros que
    estaban en el lote: si el modelo inventa uno, se descarta en vez de correr
    la numeracion del resto.
    """
    got = {}
    for line in (out or "").splitlines():
        m = _LINE_RE.match(line)
        if not m:
            continue
        n = int(m.group(1))
        if n in expected_idx:
            got[n] = m.group(2).strip()
    return got


def translate_segments(segments, target_lang, engine="claude", progress_cb=None,
                       log_cb=None, cancel_check=None, timeout=600):
    """
    Traduce el texto de cada segmento conservando start/end. Devuelve una lista
    nueva de segmentos; los que no se hayan podido traducir quedan como estaban.
    """
    def log(m):
        if log_cb:
            log_cb(m)

    def prog(f, s):
        if progress_cb:
            progress_cb(f, s)

    if not segments:
        return []

    idioma = lang_name(target_lang)
    out = [dict(s) for s in segments]
    lotes = list(_batches(segments))
    total = len(lotes)
    fallidas = 0

    log(f"Traduciendo {len(segments)} segmentos a {idioma} con '{engine}' "
        f"({total} lotes)...")

    for b, batch in enumerate(lotes):
        if cancel_check and cancel_check():
            raise RuntimeError("Cancelado.")
        rango = f"{_fmt_ts(batch[0][1].get('start', 0))}-{_fmt_ts(batch[-1][1].get('end', 0))}"
        prog(b / total, f"Traduciendo a {idioma}... lote {b + 1}/{total} ({rango})")

        # Se numera con el indice global +1 para poder mapear de vuelta directo.
        lineas = "\n".join(f"{i + 1}|{(s.get('text') or '').strip()}" for i, s in batch)
        expected = {i + 1 for i, _ in batch}
        prompt = _PROMPT.format(idioma=idioma, n=len(batch), lineas=lineas)

        try:
            got = _parse(run_cli(engine, prompt, timeout=timeout,
                                 cancel_check=cancel_check), expected)
        except RuntimeError:
            raise
        except Exception as e:
            log(f"  Lote {b + 1}/{total}: fallo ({e}). Se conserva el original.")
            fallidas += len(batch)
            continue

        faltan = 0
        for i, _seg in batch:
            txt = got.get(i + 1)
            if txt:
                out[i]["text"] = txt
            else:
                faltan += 1
        if faltan:
            fallidas += faltan
            log(f"  Lote {b + 1}/{total}: {faltan}/{len(batch)} lineas sin traducir "
                f"(se conserva el original).")

    if fallidas:
        log(f"Traduccion terminada con {fallidas} segmento(s) sin traducir.")
    else:
        log(f"Traduccion a {idioma} completada.")
    prog(1.0, f"Traduccion a {idioma} completada.")
    return out


def translate_markdown(md, target_lang, engine="claude", cancel_check=None, timeout=600):
    """Traduce un documento Markdown conservando su estructura y los [mm:ss]."""
    if not (md or "").strip():
        return md
    idioma = lang_name(target_lang)
    partes = _split_md(md)
    return "\n\n".join(
        run_cli(engine, _MD_PROMPT.format(idioma=idioma, texto=p),
                timeout=timeout, cancel_check=cancel_check).strip()
        for p in partes
    )


def _split_md(md, max_chars=9000):
    """Corta el Markdown en trozos por parrafos, sin partir una linea al medio."""
    if len(md) <= max_chars:
        return [md]
    partes, cur = [], []
    size = 0
    for block in md.split("\n\n"):
        if cur and size + len(block) > max_chars:
            partes.append("\n\n".join(cur))
            cur, size = [], 0
        cur.append(block)
        size += len(block) + 2
    if cur:
        partes.append("\n\n".join(cur))
    return partes
