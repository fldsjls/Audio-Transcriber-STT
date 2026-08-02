"""
SkeletonPreview: placeholder animado (shimmer) que se muestra mientras se busca
la informacion de la fuente. Bloques grises que recorren una onda de color con
`after(...)` — barato y no congela la UI.
"""
import customtkinter as ctk

from . import theme as T

# Onda shimmer en grises: es una animacion de carga, no un estado, asi que
# se queda dentro de la escala neutra.
_WAVE = ["#F3F3F3", "#EBEBEB", "#DEDEDE", "#EBEBEB"]


class SkeletonPreview(ctk.CTkFrame):
    def __init__(self, master):
        super().__init__(master, fg_color=T.BG, corner_radius=T.RADIUS,
                         border_width=1, border_color=T.BORDER)
        self.grid_columnconfigure(1, weight=1)
        self._blocks = []
        self._anim = None
        self._phase = 0

        # Miniatura placeholder
        thumb = ctk.CTkFrame(self, width=200, height=112, fg_color=T.MUTED, corner_radius=8)
        thumb.grid(row=0, column=0, rowspan=3, padx=(T.PAD, T.GAP), pady=T.PAD, sticky="nw")
        thumb.grid_propagate(False)
        self._blocks.append(thumb)

        # Barras (titulo, meta) a la derecha de la miniatura
        b_badge = ctk.CTkFrame(self, width=70, height=16, fg_color=T.MUTED, corner_radius=5)
        b_badge.grid(row=0, column=1, sticky="w", pady=(T.PAD, 0))
        b_title = ctk.CTkFrame(self, height=20, fg_color=T.MUTED, corner_radius=5)
        b_title.grid(row=1, column=1, sticky="we", pady=(8, 0), padx=(0, T.PAD))
        b_meta = ctk.CTkFrame(self, height=14, fg_color=T.MUTED, corner_radius=5)
        b_meta.grid(row=2, column=1, sticky="we", pady=(8, 0), padx=(0, T.PAD * 4))
        self._blocks += [b_badge, b_title, b_meta]

        # Barras de descripcion (ancho completo)
        for i, pad in enumerate(((0, T.PAD), (0, T.PAD * 3))):
            d = ctk.CTkFrame(self, height=10, fg_color=T.MUTED, corner_radius=5)
            d.grid(row=3 + i, column=0, columnspan=2, sticky="we",
                   padx=(T.PAD, pad[1]), pady=(T.GAP if i == 0 else 6, T.PAD if i == 1 else 0))
            self._blocks.append(d)

    def start(self):
        self._phase = 0
        self._pulse()

    def _pulse(self):
        for i, blk in enumerate(self._blocks):
            color = _WAVE[(self._phase + i) % len(_WAVE)]
            try:
                blk.configure(fg_color=color)
            except Exception:
                pass
        self._phase += 1
        try:
            self._anim = self.after(220, self._pulse)
        except Exception:
            self._anim = None

    def stop(self):
        if self._anim is not None:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass
            self._anim = None
