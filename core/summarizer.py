"""
Resumen/apuntes de transcripciones largas por trozos (map-reduce) con CLIs headless.

Motores soportados (ya instalados en el sistema):
  - claude   -> `claude -p`            (prompt por stdin)
  - codex    -> `codex exec ... -`     (prompt por stdin, mensaje final a archivo)
  - opencode -> `opencode run "<msg>"` (prompt como argumento)

Estrategia (basada en tecnicas probadas para contenido largo tipo podcast/clase):
  1) chunk_segments: divide la transcripcion en bloques conservando su rango de tiempo.
  2) MAP = EXTRACCION de alta cobertura: cada bloque se procesa con un prompt
     MANDATORIO que obliga a conservar TODOS los nombres propios, cifras, pasos,
     ejemplos, consejos y advertencias, descartando solo el relleno de live.
  3) REDUCE = ORGANIZAR sin comprimir: se ensamblan las notas por TEMAS en un
     documento con esquema fijo, con regla estilo Chain-of-Density (prohibido
     omitir entidades/cifras presentes en las notas).
  Nivel de detalle configurable: "breve" | "detallado" (defecto) | "apuntes".
  Si hay un solo bloque, se genera el documento directo (sin map-reduce).
"""
import os
import re
import shutil
import subprocess
import tempfile

from .ai_selection import model_arguments

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_HAN = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ffff"
_HAN_CHAR = re.compile(f"[{_HAN}]")
_MIXED_WORD = re.compile(rf"[{_HAN}]|[^\s{_HAN}]+")

ENGINES = ["claude", "codex", "opencode"]

_RESOLVED = {}


def _resolve(engine):
    """
    Ruta completa del ejecutable de la CLI. En Windows las CLIs de npm son shims
    '.CMD' que subprocess NO encuentra por su nombre pelado: hay que resolver la
    ruta completa con shutil.which.
    """
    if not _RESOLVED.get(engine):
        _RESOLVED[engine] = shutil.which(engine)
    return _RESOLVED[engine]


def engine_available(engine):
    return _resolve(engine) is not None

# ============================================================================
# Niveles de detalle
#   "breve"     -> resumen ejecutivo corto.
#   "detallado" -> apuntes por temas conservando lo accionable (por defecto).
#   "apuntes"   -> minuta/apuntes de estudio exhaustivos, maximo detalle.
# ============================================================================
DETAIL_LEVELS = ["breve", "detallado", "apuntes"]
DEFAULT_DETAIL = "detallado"

# Reglas de fidelidad y de descarte de relleno (compartidas por todos los prompts).
# Diseno basado en tecnicas probadas para resumir contenido largo (podcasts/clases):
# Chain-of-Density (no perder entidades/cifras), extraccion de alta cobertura en MAP,
# y organizacion sin compresion en REDUCE, con instrucciones MANDATORIAS y esquema fijo.
_FILLER = ("relleno de transmision en vivo: saludos y menciones a espectadores por nombre, "
           "'comenten de donde se conectan', 'compartan/compartanlo', 'denle me gusta', "
           "'saquenle captura', 'lleguemos a N personas/conectados', 'me comprometo', "
           "pedir que no se salgan, lectura de nombres del chat, y muletillas "
           "('buenisimo', 'muy bien', 'ok', 'a ver')")

_FIDELIDAD = ("Solo puedes usar informacion que APAREZCA en el texto. Esta TERMINANTEMENTE "
              "PROHIBIDO inventar, suponer o agregar datos externos. Escribe en espanol neutro.")

# ============================ MAP (extraccion por bloque) ============================
_MAP_BREVE = """# ROL
Eres un extractor de puntos clave. Recibes un FRAGMENTO ({rango}) de la transcripcion de una charla/clase/podcast.

# TAREA
Lista en vinetas los temas y puntos clave de ESTE fragmento. Conserva los nombres propios y cifras importantes.

# REGLAS (obligatorias)
- Descarta el {filler}.
- {fidelidad}
- Responde SOLO con las vinetas, sin introduccion ni cierre.

--- FRAGMENTO ({rango}) ---
{texto}
--- FIN ---"""

_MAP_DETALLE = """# ROL
Actua como un EXTRACTOR DE APUNTES experto. Recibes un FRAGMENTO ({rango}) de la transcripcion de una charla/clase/podcast en espanol.

# TAREA
EXTRAER (no resumir) toda la informacion util del fragmento, con la maxima cobertura posible.

# REGLAS OBLIGATORIAS
1. DEBES conservar TODOS los datos concretos que aparezcan: nombres propios (personas, herramientas, plataformas, marcas, paginas web, lugares), cifras (precios, porcentajes, cantidades, fechas, duraciones), pasos de un proceso, definiciones, ejemplos y casos, consejos/trucos, y advertencias o cosas prohibidas/legales.
2. Por cada herramienta / plataforma / recurso mencionado, DEBES anotar PARA QUE sirve o como se usa.
3. Esta PROHIBIDO omitir cualquier nombre propio o cifra presente en el fragmento.
4. Descarta unicamente el {filler}.
5. {fidelidad}
6. Formato: vinetas claras y densas (un hecho concreto por vinieta). Responde SOLO con las vinetas, sin preambulo ni cierre.

--- FRAGMENTO ({rango}) ---
{texto}
--- FIN ---"""

_MAP_PROMPTS = {"breve": _MAP_BREVE, "detallado": _MAP_DETALLE, "apuntes": _MAP_DETALLE}

# ============================ REDUCE (ensamblar documento) ============================
_REDUCE_BREVE = """# ROL
Eres un editor que redacta un resumen ejecutivo en espanol a partir de NOTAS por bloques de una misma charla.

# TAREA
Fusiona las notas en UN resumen breve pero fiel. Conserva los nombres propios y cifras mas importantes.

# FORMATO (Markdown, exacto)
## TL;DR
(2-4 frases con lo esencial y concreto)

## Puntos clave
- (las ideas mas importantes, con su dato concreto)

## Temas por bloque
- **{ejemplo_rango}** — (que se trata en ese tramo)

## Conclusiones
(cierre / llamadas a la accion)

# REGLAS
- {fidelidad}
- Responde UNICAMENTE con el Markdown.

--- NOTAS POR BLOQUE ---
{parciales}
--- FIN ---"""

_REDUCE_DETALLE = """# ROL
Actua como un EDITOR que redacta APUNTES DE ESTUDIO en espanol a partir de las NOTAS por bloques de una misma charla/clase/podcast.

# TAREA
ORGANIZAR y FUSIONAR las notas en un unico documento. Tu tarea NO es comprimir: es reorganizar SIN perder informacion.

# REGLAS OBLIGATORIAS
1. Antes de escribir, repasa mentalmente TODOS los nombres propios y cifras de las notas; TODOS deben aparecer en tu documento. Esta PROHIBIDO omitir un nombre propio, una cifra, un paso, un ejemplo o una advertencia presente en las notas.
2. Fusiona duplicados y elimina repeticiones, pero conservando el detalle (si algo se repite, va UNA vez y completo).
3. Alta densidad de informacion: cada frase debe aportar un hecho concreto. Nada de generalidades vacias ni relleno.
4. Organiza por TEMAS (no por tiempo).
5. {fidelidad}

# FORMATO (Markdown, exacto; omite una seccion SOLO si no hay ningun dato real para ella)
## TL;DR
(3-6 frases con lo esencial y concreto)

## Ideas y conceptos clave
- (con su detalle y dato concreto)

## Herramientas y recursos
- **Nombre** — para que sirve / como se usa / gratis o de pago

## Metodologia / pasos
1. (pasos concretos, en orden)

## Datos, cifras y ejemplos
- (precios, porcentajes, cantidades, casos y ejemplos concretos)

## Advertencias, errores y reglas
- (errores a evitar, tips, cosas prohibidas o legales)

## Conclusiones y proximos pasos
- (cierre y llamadas a la accion)

Responde UNICAMENTE con el Markdown, sin comentarios tuyos.

--- NOTAS POR BLOQUE ---
{parciales}
--- FIN ---"""

_REDUCE_APUNTES = _REDUCE_DETALLE.replace(
    "# TAREA\nORGANIZAR y FUSIONAR las notas en un unico documento. Tu tarea NO es comprimir: es reorganizar SIN perder informacion.",
    "# TAREA\nRedactar una MINUTA / APUNTES DE ESTUDIO lo mas COMPLETA posible a partir de las notas. "
    "Regla de oro: si un detalle aparece en las notas, DEBE aparecer en el resultado. Ante la duda, incluye de mas. "
    "No es un resumen: es un documento de estudio exhaustivo y bien organizado.",
)

_REDUCE_PROMPTS = {"breve": _REDUCE_BREVE, "detallado": _REDUCE_DETALLE, "apuntes": _REDUCE_APUNTES}

# ============================ SINGLE (un solo bloque) ============================
_SINGLE_BREVE = """# ROL
Eres un editor que redacta un resumen ejecutivo en espanol de una transcripcion.

# FORMATO (Markdown, exacto)
## TL;DR
(2-4 frases)

## Puntos clave
- (ideas principales con su dato concreto)

## Conclusiones
(cierre)

# REGLAS
- Descarta el {filler}.
- {fidelidad}
- Responde UNICAMENTE con el Markdown.

--- TRANSCRIPCION ---
{texto}
--- FIN ---"""

_SINGLE_DETALLE = """# ROL
Actua como un EDITOR que redacta APUNTES DE ESTUDIO en espanol de una transcripcion de charla/clase/podcast.

# REGLAS OBLIGATORIAS
1. DEBES conservar TODO lo concreto: nombres propios (personas, herramientas, plataformas, marcas, webs), cifras (precios, %, cantidades, fechas), pasos, definiciones, ejemplos, consejos y advertencias. PROHIBIDO omitir un nombre propio o cifra del texto.
2. Por cada herramienta/recurso, indica PARA QUE sirve.
3. Alta densidad: cada frase aporta un hecho concreto. Descarta el {filler}.
4. {fidelidad}

# FORMATO (Markdown, exacto; omite una seccion SOLO si no aplica)
## TL;DR
(3-6 frases)

## Ideas y conceptos clave
- (con su detalle)

## Herramientas y recursos
- **Nombre** — para que sirve / gratis o de pago

## Metodologia / pasos
1. (pasos concretos)

## Datos, cifras y ejemplos
- (precios, porcentajes, casos)

## Advertencias, errores y reglas
- (errores a evitar, tips, cosas prohibidas/legales)

## Conclusiones y proximos pasos
- (cierre)

Responde UNICAMENTE con el Markdown.

--- TRANSCRIPCION ---
{texto}
--- FIN ---"""

_SINGLE_PROMPTS = {"breve": _SINGLE_BREVE, "detallado": _SINGLE_DETALLE, "apuntes": _SINGLE_DETALLE}


def _fmt_ts(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _chunk_parts(text, max_words):
    if not _HAN_CHAR.search(text):
        yield text, len(text.split())
        return
    units = list(_MIXED_WORD.finditer(text))
    if len(units) <= max_words:
        yield text, len(units)
        return
    for index in range(0, len(units), max_words):
        start = units[index].start()
        end = units[min(index + max_words, len(units)) - 1].end()
        yield text[start:end], min(max_words, len(units) - index)


def chunk_segments(segments, max_words=2200):
    """
    Agrupa segmentos en bloques de ~max_words palabras.
    Devuelve lista de {start, end, text}.
    """
    if not segments:
        return []
    max_words = max(1, int(max_words))
    chunks = []
    cur_words, cur_text, cur_start, cur_end = 0, [], segments[0]["start"], segments[0]["end"]
    for seg in segments:
        for text, weight in _chunk_parts(seg["text"], max_words):
            if cur_words and cur_words + weight > max_words:
                chunks.append({"start": cur_start, "end": cur_end, "text": " ".join(cur_text).strip()})
                cur_words, cur_text, cur_start = 0, [], seg["start"]
            cur_text.append(text)
            cur_words += weight
            cur_end = seg["end"]
    if cur_text:
        chunks.append({"start": cur_start, "end": cur_end, "text": " ".join(cur_text).strip()})
    return chunks


def _clean_output(text):
    text = _ANSI_RE.sub("", text or "")
    lines = []
    for ln in text.splitlines():
        # opencode imprime una cabecera tipo "> build · modelo"
        if ln.strip().startswith(">") and "·" in ln:
            continue
        lines.append(ln)
    return "\n".join(lines).strip()


def run_cli(engine, prompt, timeout=600, cwd=None, cancel_check=None, *, model=None):
    """
    Ejecuta una CLI en modo headless con el prompt dado y devuelve su respuesta limpia.
    Lanza RuntimeError con detalle si falla.
    """
    if cancel_check and cancel_check():
        raise RuntimeError("已取消。")

    exe = _resolve(engine)
    if not exe:
        raise RuntimeError(f"在 PATH 中找不到 {engine} CLI。")

    cwd = cwd or tempfile.gettempdir()
    creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    model_args = model_arguments(engine, model)

    try:
        if engine == "claude":
            proc = subprocess.run(
                [exe, "-p", *model_args],
                input=prompt, capture_output=True, text=True, encoding="utf-8",
                timeout=timeout, cwd=cwd, creationflags=creationflags,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip() or "Claude 执行失败。")
            return _clean_output(proc.stdout)

        elif engine == "codex":
            with tempfile.NamedTemporaryFile("r", suffix=".txt", delete=False, encoding="utf-8") as f:
                out_file = f.name
            try:
                proc = subprocess.run(
                    [exe, "exec", "--skip-git-repo-check",
                     "--output-last-message", out_file, *model_args, "-"],
                    input=prompt, capture_output=True, text=True, encoding="utf-8",
                    timeout=timeout, cwd=cwd, creationflags=creationflags,
                )
                result = ""
                try:
                    with open(out_file, "r", encoding="utf-8") as fh:
                        result = fh.read().strip()
                except OSError:
                    pass
                if not result:
                    # Fallback: parsear stdout (quitar preambulos/tokens)
                    result = _clean_output(proc.stdout)
                if proc.returncode != 0 and not result:
                    raise RuntimeError(proc.stderr.strip() or "Codex 执行失败。")
                return result
            finally:
                try:
                    os.unlink(out_file)
                except OSError:
                    pass

        elif engine == "opencode":
            proc = subprocess.run(
                [exe, "run", *model_args, prompt],
                capture_output=True, text=True, encoding="utf-8",
                timeout=timeout, cwd=cwd, creationflags=creationflags,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip() or "OpenCode 执行失败。")
            return _clean_output(proc.stdout)

        else:
            raise RuntimeError(f"未知的摘要引擎：{engine}")

    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{engine} 执行超时（{timeout} 秒）。")
    except FileNotFoundError:
        raise RuntimeError(f"在 PATH 中找不到 {engine} CLI。")


def summarize(
    segments,
    engine="claude",
    detail=DEFAULT_DETAIL,   # "breve" | "detallado" | "apuntes"
    max_words=None,          # tamano de bloque; None -> segun nivel
    progress_cb=None,        # progress_cb(fraction, status)
    log_cb=None,             # log_cb(msg)
    cancel_check=None,
    timeout=600,
    *, model=None,
):
    """
    Genera el resumen/apuntes final (Markdown en espanol). Devuelve el string Markdown.

    detail controla cuanto se conserva:
      - "breve":     resumen ejecutivo corto.
      - "detallado": apuntes por temas conservando lo accionable (por defecto).
      - "apuntes":   minuta de estudio exhaustiva.
    """
    if detail not in DETAIL_LEVELS:
        detail = DEFAULT_DETAIL
    # Bloques mas pequenos en modo detallado/apuntes => menos perdida por bloque.
    if max_words is None:
        max_words = 2600 if detail == "breve" else 1600

    map_prompt = _MAP_PROMPTS[detail]
    reduce_prompt = _REDUCE_PROMPTS[detail]
    single_prompt = _SINGLE_PROMPTS[detail]

    def log(m):
        if log_cb:
            log_cb(m)

    def prog(f, s):
        if progress_cb:
            progress_cb(f, s)

    chunks = chunk_segments(segments, max_words=max_words)
    if not chunks:
        return "_(Sin contenido para resumir.)_"

    # Caso simple: un solo bloque -> resumen directo estructurado.
    if len(chunks) == 1:
        prog(0.1, f"正在使用 {engine} 生成摘要…")
        md = run_cli(engine, single_prompt.format(texto=chunks[0]["text"], filler=_FILLER,
                                                  fidelidad=_FIDELIDAD),
                     timeout=timeout, cancel_check=cancel_check, model=model)
        prog(1.0, "摘要已完成。")
        return md.strip()

    # MAP: apuntes por bloque.
    partials = []
    n = len(chunks)
    log(f"已将素材分成 {n} 段，正在使用 {engine} 处理…")
    for i, ch in enumerate(chunks):
        if cancel_check and cancel_check():
            raise RuntimeError("已取消。")
        rango = f"{_fmt_ts(ch['start'])}-{_fmt_ts(ch['end'])}"
        prog(i / (n + 1), f"正在处理第 {i+1}/{n} 段（{rango}）…")
        log(f"  第 {i+1}/{n} 段 [{rango}]")
        part = run_cli(engine, map_prompt.format(rango=rango, texto=ch["text"], filler=_FILLER,
                                                 fidelidad=_FIDELIDAD),
                       timeout=timeout, cancel_check=cancel_check, model=model)
        partials.append(f"### Bloque {i+1} [{rango}]\n{part.strip()}")

    # REDUCE: ensamblar el documento final.
    prog(n / (n + 1), "正在整理摘要文档…")
    log("正在整理摘要文档…")
    ejemplo_rango = f"{_fmt_ts(chunks[0]['start'])}-{_fmt_ts(chunks[0]['end'])}"
    final = run_cli(
        engine,
        reduce_prompt.format(parciales="\n\n".join(partials), ejemplo_rango=ejemplo_rango,
                             fidelidad=_FIDELIDAD),
        timeout=timeout, cancel_check=cancel_check, model=model,
    )
    prog(1.0, "摘要已完成。")
    return final.strip()
