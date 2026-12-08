"""
Renderizador ligero de Markdown a un CTkTextbox usando tags de Tkinter.

Cubre lo que generan los resumenes: encabezados (#, ##, ###), vinetas (-, *, +),
listas numeradas (1.), negritas (**...**) y parrafos. Sin dependencias externas;
al producir muchas lineas cortas, el scroll se mantiene fluido.
"""
import re

from . import theme as T

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_BULLET_RE = re.compile(r"^[-*+]\s+(.*)$")
_NUM_RE = re.compile(r"^(\d+)\.\s+(.*)$")


def _strip_inline_markers(text):
    # Para encabezados: quita ** sin procesarlos como negrita anidada.
    return _BOLD_RE.sub(r"\1", text)


def render_markdown(ctk_textbox, md):
    """Renderiza `md` (string Markdown) dentro del CTkTextbox con formato."""
    fam = T._pick_font_family()
    scaled_font = ctk_textbox._apply_font_scaling
    tw = ctk_textbox._textbox  # tkinter.Text subyacente

    ctk_textbox.configure(state="normal")
    tw.delete("1.0", "end")

    # Definir tags (idempotente).
    # Jerarquia por tamano y peso, no por color: el color queda libre para estado.
    tw.tag_configure("h1", font=scaled_font((fam, 20, "bold")), foreground=T.TEXT, spacing1=16, spacing3=8)
    tw.tag_configure("h2", font=scaled_font((fam, 15, "bold")), foreground=T.TEXT, spacing1=16, spacing3=6)
    tw.tag_configure("h3", font=scaled_font((fam, 13, "bold")), foreground=T.TEXT, spacing1=10, spacing3=4)
    tw.tag_configure("body", foreground=T.TEXT, spacing3=3, lmargin1=4, lmargin2=4)
    tw.tag_configure("bullet", foreground=T.TEXT, spacing3=3, lmargin1=20, lmargin2=36)
    tw.tag_configure("num", foreground=T.TEXT, spacing3=3, lmargin1=20, lmargin2=38)
    tw.tag_configure("bold", font=scaled_font((fam, 12, "bold")), foreground=T.TEXT)
    tw.tag_configure("accent", foreground=T.TEXT_FAINT)
    tw.tag_raise("bold")  # la negrita gana sobre el font del parrafo

    def put(text, ptag, prefix="", prefix_tag=None):
        """Inserta una linea con tag de parrafo `ptag`, procesando **negritas**."""
        start = tw.index("end-1c")
        if prefix:
            tw.insert("end", prefix, (prefix_tag,) if prefix_tag else ())
        for i, part in enumerate(_BOLD_RE.split(text)):
            if not part:
                continue
            tw.insert("end", part, ("bold",) if i % 2 == 1 else ())
        tw.insert("end", "\n")
        tw.tag_add(ptag, start, tw.index("end-1c"))

    for raw in md.split("\n"):
        s = raw.strip()
        if not s:
            tw.insert("end", "\n")
            continue
        if s.startswith("### "):
            put(_strip_inline_markers(s[4:]), "h3")
        elif s.startswith("## "):
            put(_strip_inline_markers(s[3:]), "h2")
        elif s.startswith("# "):
            put(_strip_inline_markers(s[2:]), "h1")
        elif s.startswith("---") and set(s) <= {"-"}:
            tw.insert("end", "\n")  # separador horizontal -> espacio
        else:
            mb = _BULLET_RE.match(s)
            mn = _NUM_RE.match(s)
            if mb:
                put(mb.group(1), "bullet", prefix="•  ", prefix_tag="accent")
            elif mn:
                put(mn.group(2), "num", prefix=f"{mn.group(1)}.  ", prefix_tag="accent")
            else:
                put(s, "body")

    ctk_textbox.configure(state="disabled")
