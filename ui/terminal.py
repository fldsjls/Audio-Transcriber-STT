"""
Panel de salida estilo terminal: fondo oscuro, tres luces de macOS, texto mono
y coloreado por nivel.

Es el unico bloque oscuro de la interfaz, y a proposito: es donde se mira lo que
esta pasando mientras algo corre. El nivel de cada linea se deduce de su texto
(no hace falta tocar los cientos de llamadas a log() repartidas por la app).
"""
import re

import customtkinter as ctk

from . import theme as T

# El verde se reserva para "esta etapa termino bien". Si cada linea de avance se
# pintara de verde, el color dejaria de informar y volveria a ser decoracion.
_ERR_RE = re.compile(r"^\s*(error|traceback|excep|错误|异常)|失败", re.I)
_WARN_RE = re.compile(r"^\s*(aviso|no se pudo|warning|cancelad|警告|提示|正在取消|已取消|无法)", re.I)
_OK_RE = re.compile(
    r"completad[ao]|transcripcion lista|guardado en|modelo listo|已完成|转录完成|摘要完成|已保存|模型就绪",
    re.I,
)


def _level(line):
    if _ERR_RE.search(line):
        return "err"
    if _WARN_RE.search(line):
        return "warn"
    if _OK_RE.search(line):
        return "ok"
    return "base"


class TerminalPanel(ctk.CTkFrame):
    """
    Barra con las tres luces + titulo mono + accion, y cuerpo mono desplazable.

    Expone `.textbox` (el CTkTextbox interno) para que el buscador y el boton de
    copiar sigan operando sobre el mismo widget que las demas pestanas.
    """

    def __init__(self, master, title="运行日志", on_clear=None):
        super().__init__(master, fg_color=T.TERM_BG, corner_radius=T.RADIUS_LG)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(self, fg_color=T.TERM_BAR, corner_radius=0, height=34)
        bar.grid(row=0, column=0, sticky="we")
        bar.grid_columnconfigure(4, weight=1)
        bar.grid_propagate(False)

        for i, color in enumerate((T.LUZ_R, T.LUZ_A, T.LUZ_V)):
            dot = ctk.CTkLabel(bar, text="", width=11, height=11, corner_radius=6,
                               fg_color=color)
            dot.grid(row=0, column=i, padx=(9 if i == 0 else 3, 0), pady=11)

        ctk.CTkLabel(bar, text=title, font=T.mono(11), text_color=T.TERM_MUTED,
                     anchor="w").grid(row=0, column=3, sticky="w", padx=(12, 0))

        self._clear_btn = ctk.CTkButton(
            bar, text="清空", width=64, height=20, font=T.font(11),
            corner_radius=5, fg_color="transparent", border_width=1,
            border_color=T.TERM_LINE, text_color=T.TERM_MUTED,
            hover_color=T.TERM_LINE, command=on_clear or self.clear)
        self._clear_btn.grid(row=0, column=5, sticky="e", padx=(0, 10))

        self.textbox = ctk.CTkTextbox(
            self, font=T.mono(11), wrap="word", undo=False, border_width=0,
            fg_color=T.TERM_BG, text_color=T.TERM_FG,
            scrollbar_button_color=T.TERM_LINE,
            scrollbar_button_hover_color=T.TERM_MUTED,
        )
        self.textbox.grid(row=1, column=0, sticky="nsew", padx=12, pady=(8, 12))

        tw = self.textbox._textbox
        fam = T._pick_mono_family()
        tw.tag_configure("base", foreground=T.TERM_FG)
        tw.tag_configure("ok", foreground=T.TERM_OK)
        tw.tag_configure("err", foreground=T.TERM_ERR)
        tw.tag_configure("warn", foreground=T.TERM_WARN)
        tw.tag_configure("info", foreground=T.TERM_MUTED)
        tw.configure(spacing1=1, spacing3=1, font=(fam, 11))

        self._empty = True
        self._show_placeholder()

    # ---------------- API ----------------
    def append(self, text):
        """Anade texto, coloreando cada linea segun su nivel."""
        if not text:
            return
        if self._empty:
            self._clear_placeholder()
        self.textbox.configure(state="normal")
        tw = self.textbox._textbox
        for line in text.splitlines(keepends=True):
            tw.insert("end", line, (_level(line),))
        self.textbox.see("end")
        self.textbox.configure(state="disabled")

    def clear(self):
        self.textbox.configure(state="normal")
        self.textbox.delete("1.0", "end")
        self.textbox.configure(state="disabled")
        self._empty = True
        self._show_placeholder()

    def get_text(self):
        return self.textbox.get("1.0", "end").strip() if not self._empty else ""

    # ---------------- interno ----------------
    def _show_placeholder(self):
        self.textbox.configure(state="normal")
        self.textbox._textbox.insert("1.0", "暂无运行日志", ("info",))
        self.textbox.configure(state="disabled")

    def _clear_placeholder(self):
        self.textbox.configure(state="normal")
        self.textbox.delete("1.0", "end")
        self.textbox.configure(state="disabled")
        self._empty = False
