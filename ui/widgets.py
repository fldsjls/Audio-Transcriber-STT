"""Widgets reutilizables: StatusChip y PreviewCard adaptativa (hint/compact/full)."""
import customtkinter as ctk

from . import theme as T


_SOURCE_LABELS = {"audio": "音频", "video": "视频", "url": "链接", "enlace": "链接"}


def source_label(kind):
    """Display a media source type while keeping its stored identifier intact."""
    return _SOURCE_LABELS.get(kind.strip().casefold(), kind) if kind else ""


class StatusChip(ctk.CTkFrame):
    """
    Pill con un punto de color y una etiqueta: el punto es lo unico que lleva
    color, y solo porque informa (ok / pendiente / error / neutro).
    """

    COLORS = {"ok": T.OK, "pend": T.PEND, "err": T.ERR, "none": T.TEXT_FAINT}

    def __init__(self, master, text="", state="none"):
        super().__init__(master, fg_color=T.BG_SUBTLE, corner_radius=T.RADIUS_PILL,
                         border_width=1, border_color=T.BORDER, height=24)
        # font minuscula: sin texto, un CTkLabel igual reserva el alto de su fuente
        # y el punto saldria ovalado en vez de redondo.
        self._dot = ctk.CTkLabel(self, text="", width=6, height=6, corner_radius=3,
                                 font=ctk.CTkFont(size=1),
                                 fg_color=self.COLORS.get(state, T.TEXT_FAINT))
        self._dot.grid(row=0, column=0, padx=(9, 5), pady=6)
        self._lbl = ctk.CTkLabel(self, text=text, font=T.font(11, "bold"),
                                 text_color=T.TEXT_MUTED)
        self._lbl.grid(row=0, column=1, padx=(0, 10), pady=(4, 5))

    def set(self, text=None, state=None):
        if text is not None:
            self._lbl.configure(text=text)
        if state is not None:
            self._dot.configure(fg_color=self.COLORS.get(state, T.TEXT_FAINT))


class SectionTitle(ctk.CTkLabel):
    """Titulo de seccion: chico, en mayusculas y gris. Ordena sin gritar."""

    def __init__(self, master, text):
        super().__init__(master, text=text.upper(), font=T.font(11, "bold"),
                         text_color=T.TEXT_MUTED, anchor="w")


def primary_button(master, text, command=None, height=38, **kw):
    """Relleno negro. UNO SOLO por pantalla: es la accion que se espera."""
    kw.setdefault("font", T.font(13, "bold"))
    return ctk.CTkButton(master, text=text, command=command, height=height,
                         corner_radius=T.RADIUS_BTN, fg_color=T.PRIMARY,
                         hover_color=T.PRIMARY_HOV, text_color=T.PRIMARY_FG,
                         border_width=0, **kw)


def ghost_button(master, text, command=None, height=38, **kw):
    """Transparente con borde. El borde se oscurece al pasar por encima."""
    kw.setdefault("font", T.font(13))
    btn = ctk.CTkButton(master, text=text, command=command, height=height,
                        corner_radius=T.RADIUS_BTN, fg_color="transparent",
                        hover_color=T.BG_SUBTLE, text_color=T.TEXT,
                        border_width=1, border_color=T.BORDER, **kw)
    btn.bind("<Enter>", lambda e: btn.configure(border_color=T.BORDER_HOV))
    btn.bind("<Leave>", lambda e: btn.configure(border_color=T.BORDER))
    return btn


def danger_button(master, text, command=None, height=38, **kw):
    """Solo para cancelar/destruir: el rojo aqui informa consecuencia."""
    kw.setdefault("font", T.font(13, "bold"))
    return ctk.CTkButton(master, text=text, command=command, height=height,
                         corner_radius=T.RADIUS_BTN, fg_color="transparent",
                         hover_color="#FDECEC", text_color=T.ERR,
                         border_width=1, border_color=T.ERR, **kw)


def option_menu(master, values, variable, width=220, **kw):
    """Selector neutro: fondo sutil, borde fino, sin color de marca."""
    return ctk.CTkOptionMenu(
        master, values=values, variable=variable, width=width,
        font=T.font(12), corner_radius=T.RADIUS_BTN,
        fg_color=T.BG_SUBTLE, button_color=T.BG_SUBTLE,
        button_hover_color=T.BG_CARD, text_color=T.TEXT,
        dropdown_fg_color=T.BG, dropdown_hover_color=T.BG_SUBTLE,
        dropdown_text_color=T.TEXT, dropdown_font=T.font(12), **kw)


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
        super().__init__(master, fg_color=T.BG, corner_radius=T.RADIUS,
                         border_width=1, border_color=T.BORDER)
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
            f, text="请先选择音频、视频或输入链接。",
            font=T.font(12), text_color=T.TEXT_FAINT, anchor="w", justify="left")
        self._hint_lbl.grid(row=0, column=0, sticky="w", padx=T.PAD, pady=12)
        return f

    def _build_compact(self):
        f = ctk.CTkFrame(self, fg_color="transparent")
        f.grid_columnconfigure(1, weight=1)
        # A media label takes the place of a missing thumbnail.
        self._tile = ctk.CTkLabel(
            f, text="音频", width=60, height=60, fg_color=T.BG_SUBTLE,
            corner_radius=T.RADIUS, text_color=T.TEXT_MUTED, font=T.mono(12, "bold"))
        self._tile.grid(row=0, column=0, rowspan=2, padx=(T.PAD, T.GAP), pady=T.PAD, sticky="nw")
        self._c_title = ctk.CTkLabel(
            f, text="", font=T.font(14, "bold"), text_color=T.FG, anchor="w",
            justify="left", wraplength=360)
        self._c_title.grid(row=0, column=1, sticky="w", pady=(T.PAD, 0), padx=(0, T.PAD))
        self._c_sub = ctk.CTkLabel(
            f, text="", font=T.mono(11), text_color=T.TEXT_MUTED, anchor="w", justify="left")
        self._c_sub.grid(row=1, column=1, sticky="w", pady=(2, T.PAD), padx=(0, T.PAD))
        return f

    def _build_full(self):
        f = ctk.CTkFrame(self, fg_color="transparent")
        f.grid_columnconfigure(1, weight=1)
        self.thumb = ctk.CTkLabel(
            f, text="", width=200, height=112, fg_color=T.BG_SUBTLE, corner_radius=8,
            text_color=T.TEXT_FAINT, font=T.font(11))
        self.thumb.grid(row=0, column=0, rowspan=3, padx=(T.PAD, T.GAP), pady=T.PAD, sticky="nw")
        self.badge = ctk.CTkLabel(
            f, text="", fg_color=T.BG_SUBTLE, corner_radius=T.RADIUS_PILL,
            text_color=T.TEXT_MUTED, font=T.font(10, "bold"), padx=10)
        self.badge.grid(row=0, column=1, sticky="w", pady=(T.PAD, 0))
        self.title = ctk.CTkLabel(
            f, text="", font=T.font(15, "bold"), text_color=T.TEXT, anchor="w",
            justify="left", wraplength=175)
        self.title.grid(row=1, column=1, sticky="w", pady=(4, 0))
        self.meta = ctk.CTkLabel(
            f, text="", font=T.mono(11), text_color=T.TEXT_MUTED, anchor="w", justify="left")
        self.meta.grid(row=2, column=1, sticky="w", pady=(2, 0))
        self.desc = ctk.CTkLabel(
            f, text="", font=T.font(11), text_color=T.TEXT_MUTED, anchor="nw",
            justify="left", wraplength=430)
        self.desc.grid(row=3, column=0, columnspan=2, sticky="we", padx=T.PAD, pady=(0, T.PAD))
        return f

    def _switch(self, frame):
        for fr in (self._hint, self._compact, self._full):
            fr.grid_remove()
        frame.grid(row=0, column=0, sticky="nsew")

    # ---------- API publica ----------
    def show_hint(self, msg="请先选择音频、视频或输入链接。"):
        self._thumb_img = None
        self._hint_lbl.configure(text=msg)
        self._switch(self._hint)

    def show_compact(self, *, title, kind="Audio", size_mb=None, duration=None):
        label = source_label(kind)
        local = label in ("音频", "视频")
        self._tile.configure(text=label if local else "链接")
        self._c_title.configure(text=title or "未命名")
        parts = ["本地文件", label] if local else ["链接"]
        if not local and label and label != "链接":
            parts.append(label)
        if size_mb:
            parts.append(f"{size_mb:.1f} MB")
        if duration:
            parts.append(_fmt_dur(duration))
        self._c_sub.configure(text="  ·  ".join(parts))
        self._switch(self._compact)

    def show_full(self, *, title, uploader=None, duration=None, platform=None,
                  description=None, cover=None):
        self.title.configure(text=title or "未命名", text_color=T.TEXT)
        parts = []
        if uploader:
            parts.append(uploader)
        if duration:
            parts.append(_fmt_dur(duration))
        self.meta.configure(text="  ·  ".join(parts))
        self.badge.configure(text=f" {source_label(platform)} " if platform else "")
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
            self.thumb.configure(image=None, text="暂无预览", fg_color=T.BG_SUBTLE)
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
