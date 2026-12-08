"""
Render de la transcripcion con timestamps clicables + controlador de busqueda.

- render_transcript: cada segmento en su linea, con `[mm:ss]` clicable (un solo tag
  con un binding que deduce el segmento por el numero de linea → escala a miles de
  lineas sin miles de bindings).
- SearchController: resalta coincidencias en un CTkTextbox, con next/prev.
"""
from . import theme as T


def _fmt_ts(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def render_transcript(ctk_textbox, segments, on_ts_click):
    """
    Pinta la transcripcion con timestamps clicables. `on_ts_click(seconds)` se llama
    al hacer click en un `[mm:ss]`.
    """
    tw = ctk_textbox._textbox
    tw._ts_segments = segments  # para el handler

    ctk_textbox.configure(state="normal")
    tw.delete("1.0", "end")
    # El timestamp es un dato: mono y gris. Es clicable, asi que se subraya.
    timestamp_font = ctk_textbox._apply_font_scaling(T.mono(11))
    tw.tag_configure("ts", foreground=T.TEXT_MUTED, font=timestamp_font,
                     underline=True)
    tw.tag_configure("body", foreground=T.TEXT)

    for seg in segments:
        # El subrayado va solo sobre el [mm:ss]; los espacios de separacion van
        # fuera del tag para que no quede una raya arrastrandose hasta el texto.
        tw.insert("end", f"[{_fmt_ts(seg.get('start', 0))}]", ("ts",))
        tw.insert("end", "  ", ("body",))
        tw.insert("end", (seg.get("text") or "").strip() + "\n", ("body",))

    def _on_click(event):
        try:
            idx = tw.index(f"@{event.x},{event.y}")
            line = int(idx.split(".")[0])
            segs = getattr(tw, "_ts_segments", [])
            if 1 <= line <= len(segs):
                on_ts_click(segs[line - 1].get("start", 0))
        except Exception:
            pass
        return "break"

    def _enter(_e):
        tw.configure(cursor="hand2")

    def _leave(_e):
        tw.configure(cursor="xterm")

    tw.tag_bind("ts", "<Button-1>", _on_click)
    tw.tag_bind("ts", "<Enter>", _enter)
    tw.tag_bind("ts", "<Leave>", _leave)
    ctk_textbox.configure(state="disabled")


class SearchController:
    """Keep search highlights and navigation in sync with the rendered text."""

    def __init__(self, ctk_textbox, on_change=None):
        self.tw = ctk_textbox._textbox
        self.query = ""
        self.matches = []
        self.idx = -1
        self._dirty = False
        self._on_change = on_change
        self.tw.tag_configure("search", background=T.HL_BG, foreground=T.TEXT)
        self.tw.tag_configure("search_cur", background=T.HL_CUR_BG, foreground=T.TEXT)
        self.tw.edit_modified(False)
        self.tw.bind("<<Modified>>", self._content_changed, add="+")

    def _content_changed(self, _event):
        if not self.tw.edit_modified():
            return
        self._dirty = True
        self.tw.edit_modified(False)
        if self._on_change is not None:
            self._on_change()

    def needs_refresh(self, query):
        return self.query != (query or "").strip() or self._dirty or self.tw.edit_modified()

    def clear(self):
        self.tw.tag_remove("search", "1.0", "end")
        self.tw.tag_remove("search_cur", "1.0", "end")
        self.query = ""
        self.matches = []
        self.idx = -1
        self._dirty = False
        self.tw.edit_modified(False)

    def search(self, query, *, preserve=False, backwards=False, reveal=True):
        query = (query or "").strip()
        previous = None
        if preserve and query == self.query and self.matches:
            # Tk moves tags with their text when an edit shifts an existing hit.
            span = tuple(map(str, self.tw.tag_ranges("search_cur")))
            previous = span if len(span) == 2 else self.matches[self.idx]
        self.clear()
        self.query = query
        if not query:
            return 0
        start = "1.0"
        while True:
            pos = self.tw.search(query, start, stopindex="end", nocase=True)
            if not pos:
                break
            end = self.tw.index(f"{pos}+{len(query)}c")
            self.tw.tag_add("search", pos, end)
            self.matches.append((pos, end))
            start = end
        if self.matches:
            if previous in self.matches:
                self.idx = self.matches.index(previous)
            else:
                self.idx = len(self.matches) - 1 if backwards else 0
            self._focus(reveal=reveal)
        return len(self.matches)

    def next(self):
        if self.matches:
            self.idx = (self.idx + 1) % len(self.matches)
            self._focus()

    def prev(self):
        if self.matches:
            self.idx = (self.idx - 1) % len(self.matches)
            self._focus()

    def current(self):
        return (self.idx + 1) if self.matches else 0

    def reveal_current(self):
        if self.matches:
            self.tw.see(self.matches[self.idx][0])

    def _focus(self, *, reveal=True):
        self.tw.tag_remove("search_cur", "1.0", "end")
        pos, end = self.matches[self.idx]
        self.tw.tag_add("search_cur", pos, end)
        self.tw.tag_raise("search_cur")
        if reveal:
            self.reveal_current()
