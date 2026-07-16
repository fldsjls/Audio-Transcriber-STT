"""Widgets reutilizables: PreviewCard adaptativa (hint / compact / full)."""
import customtkinter as ctk

from . import theme as T


class PreviewCard(ctk.CTkFrame):
    """
    Tarjeta de preview con tres estados que se acomodan a la info disponible:
      - hint:    una linea slim ("Carga una fuente...") cuando no hay nada.
      - compact: icono de tipo + nombre + (tipo · tamano · duracion) para archivos
                 locales SIN caratula (la UI no muestra un recuadro vacio).
      - full:    miniatura + titulo + autor + duracion + badge + descripcion
                 (URLs, o locales con caratula/frame).
    """

    def __init__(self, master):
        super().__init__(master, fg_color=T.SURFACE, corner_radius=T.RADIUS)
        self.grid_columnconfigure(0, weight=1)
        self._thumb_img = None

        self._hint = self._build_hint()
        self._compact = self._build_compact()
        self._full = self._build_full()
        self.show_hint()

    # ---------- construccion de sub-layouts ----------
    def _build_hint(self):
        f = ctk.CTkFrame(self, fg_color="transparent")
        f.grid_columnconfigure(0, weight=1)
        self._hint_lbl = ctk.CTkLabel(
            f, text="Carga una fuente para ver su informacion.",
            font=T.font(12), text_color=T.FG_MUTED, anchor="w", justify="left")
        self._hint_lbl.grid(row=0, column=0, sticky="w", padx=T.PAD, pady=12)
        return f

    def _build_compact(self):
        f = ctk.CTkFrame(self, fg_color="transparent")
        f.grid_columnconfigure(1, weight=1)
        # Tile de tipo (AUD/VID) en vez de un recuadro vacio grande
        self._tile = ctk.CTkLabel(
            f, text="AUD", width=60, height=60, fg_color=T.MUTED, corner_radius=10,
            text_color=T.ACCENT, font=T.font(13, "bold"))
        self._tile.grid(row=0, column=0, rowspan=2, padx=(T.PAD, T.GAP), pady=T.PAD, sticky="nw")
        self._c_title = ctk.CTkLabel(
            f, text="", font=T.font(14, "bold"), text_color=T.FG, anchor="w",
            justify="left", wraplength=360)
        self._c_title.grid(row=0, column=1, sticky="w", pady=(T.PAD, 0), padx=(0, T.PAD))
        self._c_sub = ctk.CTkLabel(
            f, text="", font=T.font(12), text_color=T.FG_MUTED, anchor="w", justify="left")
        self._c_sub.grid(row=1, column=1, sticky="w", pady=(2, T.PAD), padx=(0, T.PAD))
        return f

    def _build_full(self):
        f = ctk.CTkFrame(self, fg_color="transparent")
        f.grid_columnconfigure(1, weight=1)
        self.thumb = ctk.CTkLabel(
            f, text="", width=200, height=112, fg_color=T.MUTED, corner_radius=8,
            text_color=T.FG_MUTED, font=T.font(11))
        self.thumb.grid(row=0, column=0, rowspan=3, padx=(T.PAD, T.GAP), pady=T.PAD, sticky="nw")
        self.badge = ctk.CTkLabel(
            f, text="", fg_color=T.SURFACE_2, corner_radius=6,
            text_color=T.ACCENT, font=T.font(11, "bold"), padx=8)
        self.badge.grid(row=0, column=1, sticky="w", pady=(T.PAD, 0))
        self.title = ctk.CTkLabel(
            f, text="", font=T.font(15, "bold"), text_color=T.FG, anchor="w",
            justify="left", wraplength=250)
        self.title.grid(row=1, column=1, sticky="w", pady=(4, 0))
        self.meta = ctk.CTkLabel(
            f, text="", font=T.font(12), text_color=T.FG_MUTED, anchor="w", justify="left")
        self.meta.grid(row=2, column=1, sticky="w", pady=(2, 0))
        self.desc = ctk.CTkLabel(
            f, text="", font=T.font(11), text_color=T.FG_MUTED, anchor="nw",
            justify="left", wraplength=560)
        self.desc.grid(row=3, column=0, columnspan=2, sticky="we", padx=T.PAD, pady=(0, T.PAD))
        return f

    def _switch(self, frame):
        for fr in (self._hint, self._compact, self._full):
            fr.grid_remove()
        frame.grid(row=0, column=0, sticky="nsew")

    # ---------- API publica ----------
    def show_hint(self, msg="Carga una fuente para ver su informacion."):
        self._thumb_img = None
        self._hint_lbl.configure(text=msg)
        self._switch(self._hint)

    def show_compact(self, *, title, kind="Audio", size_mb=None, duration=None):
        self._tile.configure(text="VID" if kind.lower().startswith("v") else "AUD")
        self._c_title.configure(text=title or "Sin titulo")
        parts = [f"Archivo · {kind}"]
        if size_mb:
            parts.append(f"{size_mb:.1f} MB")
        if duration:
            parts.append(_fmt_dur(duration))
        self._c_sub.configure(text="  ·  ".join(parts))
        self._switch(self._compact)

    def show_full(self, *, title, uploader=None, duration=None, platform=None,
                  description=None, cover=None):
        self.title.configure(text=title or "Sin titulo", text_color=T.FG)
        parts = []
        if uploader:
            parts.append(uploader)
        if duration:
            parts.append(_fmt_dur(duration))
        self.meta.configure(text="  ·  ".join(parts))
        self.badge.configure(text=f" {platform} " if platform else "")
        if description:
            d = " ".join(description.strip().split())
            if len(d) > 320:
                d = d[:320].rstrip() + "…"
            self.desc.configure(text=d)
        else:
            self.desc.configure(text="")
        if cover is not None:
            self.set_thumbnail(cover)
        else:
            self._thumb_img = None
            self.thumb.configure(image=None, text="Sin vista previa", fg_color=T.MUTED)
        self._switch(self._full)

    def set_thumbnail(self, pil_image):
        """Fija la miniatura (modo full). Se llama en el hilo principal."""
        if pil_image is None:
            return
        self._thumb_img = ctk.CTkImage(light_image=pil_image, dark_image=pil_image, size=(200, 112))
        self.thumb.configure(image=self._thumb_img, text="")
        self._switch(self._full)


def _fmt_dur(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 60 * 60)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
