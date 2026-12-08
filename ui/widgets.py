"""Shared controls for the main and course windows."""

from functools import lru_cache
import tkinter as tk
from tkinter import font as tkfont

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps, ImageTk

from . import theme as T
from .overflow import FullTextHint, OverflowText, fit_text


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
        self._lbl = ctk.CTkLabel(self, text=text, font=T.settings_font(),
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
    kw.setdefault("font", T.settings_font())
    btn = ctk.CTkButton(master, text=text, command=command, height=height,
                        corner_radius=T.RADIUS_BTN, fg_color="transparent",
                        hover_color=T.BG_SUBTLE, text_color=T.TEXT,
                        border_width=1, border_color=T.BORDER, **kw)
    btn.bind("<Enter>", lambda e: btn.configure(border_color=T.BORDER_HOV))
    btn.bind("<Leave>", lambda e: btn.configure(border_color=T.BORDER))
    return btn


def danger_button(master, text, command=None, height=38, **kw):
    """Solo para cancelar/destruir: el rojo aqui informa consecuencia."""
    kw.setdefault("font", T.font(12, "bold"))
    return ctk.CTkButton(master, text=text, command=command, height=height,
                         corner_radius=T.RADIUS_BTN, fg_color="transparent",
                         hover_color="#FDECEC", text_color=T.ERR,
                         border_width=1, border_color=T.ERR, **kw)


class _OverflowOptionMenu(ctk.CTkOptionMenu):
    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self._overflow = OverflowText(
            self, padding=self.cget("height") + self.cget("corner_radius") + 6,
            set_display=lambda text: self._text_label.configure(text=text),
        )
        self._overflow.set(self.get())

    def _draw(self, no_color_updates=False):
        super()._draw(no_color_updates)
        canvas = self._canvas
        canvas.itemconfigure("dropdown_arrow", state=tk.HIDDEN)
        x = self._apply_widget_scaling(self._current_width - self._current_height / 2)
        y = self._apply_widget_scaling(self._current_height / 2)
        dx = self._apply_widget_scaling(5.5)
        dy = self._apply_widget_scaling(2.5)
        points = (x - dx, y - dy, x, y + dy, x + dx, y - dy)
        color = self._text_color_disabled if self._state == tk.DISABLED else self._text_color
        appearance = self._apply_appearance_mode(color)
        stroke = self._apply_widget_scaling(2.0)
        if canvas.find_withtag("menu_chevron"):
            canvas.coords("menu_chevron", *points)
            canvas.itemconfigure("menu_chevron", fill=appearance, width=stroke)
        else:
            canvas.create_line(*points, tags="menu_chevron", fill=appearance, width=stroke,
                               joinstyle=tk.ROUND, capstyle=tk.ROUND)
        canvas.tag_raise("menu_chevron")

    def set(self, value):
        if value != self.get():
            super().set(value)
            self._overflow.set(self.get())

    def _variable_callback(self, var_name, index, mode):
        if not self._variable_callback_blocked:
            self._current_value = self._variable.get()
            self._overflow.set(self.get())

    def _dropdown_callback(self, value):
        self.set(value)
        if self._command is not None:
            self._command(value)


def option_menu(master, values, variable, width=220, **kw):
    """A fixed-width settings selector that keeps the selected value intact."""
    kw.setdefault("font", T.settings_font())
    kw.setdefault("dropdown_font", kw["font"])
    kw.setdefault("dynamic_resizing", False)
    return _OverflowOptionMenu(
        master, values=values, variable=variable, width=width, corner_radius=T.RADIUS_BTN,
        fg_color=T.BG_SUBTLE, button_color=T.BG_SUBTLE, button_hover_color=T.BG_CARD,
        text_color=T.TEXT, dropdown_fg_color=T.BG, dropdown_hover_color=T.BG_SUBTLE,
        dropdown_text_color=T.TEXT, **kw)


class SourceEntry(ctk.CTkEntry):
    """Show a compact resting value while the native editor keeps the original."""

    def __init__(self, master, *, on_change=None, copy_full=False, **kwargs):
        self._value = tk.StringVar(master=master)
        super().__init__(master, textvariable=self._value, **kwargs)
        self._on_change = on_change
        self._compact_text = ""
        self._font_spec = None
        self._measure_font = None
        self._focus_job = None
        self._overlay = tk.Label(self._entry, anchor="w", padx=1, pady=0, borderwidth=0)
        for widget in (self._overlay, self._canvas):
            widget.bind("<Button-1>", self._queue_editor_focus, add="+")
        self._hint = FullTextHint(self, lambda: self.get() if self._compact_text else "",
                                  target=self._overlay)
        for event in ("<Configure>", "<FocusIn>", "<FocusOut>"):
            self._entry.bind(event, self._present, add="+")
        if copy_full:
            self._copy_menu = tk.Menu(self, tearoff=False)
            self._copy_menu.add_command(label="复制完整内容", command=self._copy_full_value)
            for widget in (self._entry, self._overlay, self._canvas):
                widget.bind("<Button-3>", self._show_copy_menu, add="+")
            self._entry.bind("<Control-a>", self._select_value, add="+")
        self._value_trace = self._value.trace_add("write", self._value_changed)
        self._update_cursor()

    def set(self, value):
        self._value.set(value)

    def configure(self, require_redraw=False, **kwargs):
        super().configure(require_redraw=require_redraw, **kwargs)
        if hasattr(self, "_overlay"):
            if "state" in kwargs:
                self._update_cursor()
            self._present()

    def _update_cursor(self):
        cursor = "arrow" if self._entry.cget("state") == tk.DISABLED else "xterm"
        for widget in (self._entry, self._overlay, self._canvas):
            widget.configure(cursor=cursor)

    def _queue_editor_focus(self, event):
        if self._entry.cget("state") == tk.DISABLED:
            return
        if self._focus_job is not None:
            self.after_cancel(self._focus_job)
        # CTk focuses the clicked child in its global handler. Focus the editor
        # after that handler has run so the resting label cannot keep focus.
        x = event.x_root - self._entry.winfo_rootx()
        self._focus_job = self.after_idle(self._focus_editor, x)

    def _focus_editor(self, x):
        self._focus_job = None
        if self._entry.winfo_ismapped() and self._entry.cget("state") != tk.DISABLED:
            self._entry.focus_set()
            self._entry.icursor(f"@{x}")
            self._entry.selection_clear()

    def _select_value(self, _event):
        if self._entry.cget("state") != tk.DISABLED:
            self._entry.selection_range(0, tk.END)
        return "break"

    def _show_copy_menu(self, event):
        self._hint.hide()
        self._copy_menu.entryconfigure(0, state=tk.NORMAL if self.get() else tk.DISABLED)
        try:
            self._copy_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._copy_menu.grab_release()
        return "break"

    def _copy_full_value(self):
        value = self.get()
        if value:
            self.clipboard_clear()
            self.clipboard_append(value)

    def _value_changed(self, *_):
        self._hint.hide()
        self._present()
        if self._on_change is not None:
            self._on_change()

    def _present(self, _event=None):
        self._compact_text = ""
        if self.focus_get() is self._entry:
            self._hint.hide()
            self._overlay.place_forget()
            return
        width = self._entry.winfo_width()
        if width <= 1:
            return
        spec = self._entry.cget("font")
        if self._font_spec != spec:
            self._measure_font = tkfont.Font(root=self, font=spec)
            self._font_spec = spec
        raw = self.get()
        if raw:
            shown = fit_text(raw, width - 5, self._measure_font.measure, middle=True)
            if shown == raw:
                self._overlay.place_forget()
                return
            self._compact_text = shown
            foreground = self._entry.cget("fg")
        else:
            placeholder = self.cget("placeholder_text") or ""
            shown = fit_text(placeholder, width - 5, self._measure_font.measure)
            foreground = self._apply_appearance_mode(self.cget("placeholder_text_color"))

        self._overlay.configure(
            text=shown, font=spec, fg=foreground, bg=self._entry.cget("bg"),
        )
        self._overlay.place(x=0, y=0, relwidth=1, relheight=1)

    def destroy(self):
        if self._focus_job is not None:
            self.after_cancel(self._focus_job)
        self._value.trace_remove("write", self._value_trace)
        super().destroy()


_CARD_SUPERSAMPLING = 4


@lru_cache(maxsize=32)
def _card_surface(size, radius, stroke, background, fill, border):
    width, height = (dimension * _CARD_SUPERSAMPLING for dimension in size)
    surface = Image.new("RGB", (width, height), background)
    ImageDraw.Draw(surface).rounded_rectangle(
        (0, 0, width - 1, height - 1), radius=radius, fill=fill, outline=border, width=stroke,
    )
    return surface.resize(size, Image.Resampling.BOX)


class PreviewCard(ctk.CTkFrame):
    """A short, bordered preview well with a stable height in every state."""

    def __init__(self, master):
        self._surface_key = None
        self._surface_item = None
        self._surface_image = None
        super().__init__(master, height=52, fg_color=T.BG, corner_radius=T.RADIUS,
                         border_width=1, border_color=T.BORDER)
        self._canvas.bind("<Configure>", self._redraw_surface, add="+")
        self.grid_propagate(False)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)
        self._thumb_img = None
        self.thumb = ctk.CTkLabel(
            self, text="", width=72, height=40, corner_radius=T.RADIUS_BTN,
            fg_color=T.BG_SUBTLE, text_color=T.TEXT_MUTED, font=T.settings_font(11),
        )
        self._info = ctk.CTkFrame(self, fg_color="transparent")
        self._info.grid_columnconfigure(0, weight=1)
        self.title = ctk.CTkLabel(self._info, text="", width=0, height=18,
                                  anchor="w", font=T.settings_font(), text_color=T.TEXT)
        self.title.grid(row=0, column=0, sticky="ew")
        self._title_text = OverflowText(self.title)
        self.meta = ctk.CTkLabel(self._info, text="", width=0, height=16,
                                 anchor="w", font=T.settings_font(11), text_color=T.TEXT_MUTED)
        self.meta.grid(row=1, column=0, sticky="ew")
        self._meta_text = OverflowText(self.meta)

    def _redraw_surface(self, _event):
        self._draw()

    def _draw(self, no_color_updates=False):
        # Use the actual canvas dimensions so the last pixel of each edge is painted at fractional DPI.
        if not self._canvas.winfo_exists():
            return
        size = self._canvas.winfo_width(), self._canvas.winfo_height()
        if min(size) <= 1:
            return
        radius = round(self._apply_widget_scaling(self._corner_radius) * _CARD_SUPERSAMPLING)
        stroke = round(self._apply_widget_scaling(self._border_width) * _CARD_SUPERSAMPLING)
        colors = tuple(self._apply_appearance_mode(color) for color in (
            self._bg_color, self._bg_color if self._fg_color == "transparent" else self._fg_color, self._border_color,
        ))
        key = size, radius, stroke, colors
        if key == self._surface_key:
            return
        rgb = [tuple(channel // 257 for channel in self.winfo_rgb(color)) for color in colors]
        photo = ImageTk.PhotoImage(_card_surface(size, radius, stroke, *rgb), master=self)
        if self._surface_item is None:
            self._surface_item = self._canvas.create_image(0, 0, anchor=tk.NW, image=photo)
        else:
            self._canvas.itemconfigure(self._surface_item, image=photo)
        self._surface_image = photo
        self._surface_key = key

    def _clear_thumbnail(self):
        self.thumb.configure(image="")
        self._thumb_img = None

    def show_hint(self, msg=""):
        self._clear_thumbnail()
        self.thumb.grid_remove()
        self._info.grid_remove()

    def show_compact(self, *, title, kind="Audio", size_mb=None, duration=None):
        self.show_full(title=title, duration=duration, platform=kind)

    def show_full(self, *, title, uploader=None, duration=None, platform=None,
                  description=None, cover=None, detail=""):
        self._clear_thumbnail()
        self.thumb.configure(text=source_label(platform) or "来源")
        self.thumb.grid(row=0, column=0, padx=(7, 8))
        self._info.grid(row=0, column=1, sticky="ew", padx=(0, 7))
        self._title_text.set(title or "未命名")
        duration_text = _fmt_dur(duration) if duration else ""
        self._meta_text.set(" · ".join(value for value in (duration_text, detail) if value))
        if cover is not None:
            self.set_thumbnail(cover)

    def set_thumbnail(self, pil_image):
        if pil_image is None:
            return
        image = ImageOps.contain(pil_image, (144, 80), Image.Resampling.LANCZOS)
        size = max(1, image.width // 2), max(1, image.height // 2)
        thumbnail = ctk.CTkImage(light_image=image, dark_image=image, size=size)
        self.thumb.configure(image=thumbnail)
        self.thumb.configure(text="")
        self._thumb_img = thumbnail


def _fmt_dur(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 60 * 60)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
