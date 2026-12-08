"""Single-line text that discloses its full value on hover."""

import tkinter as tk
from tkinter import font as tkfont

from . import theme as T


def fit_text(value, width, measure, *, middle=False):
    """Return the longest fitting text using the live font's pixel widths."""
    line = " ".join(value.splitlines())
    if measure(line) <= width:
        return line
    marker = "…"
    if measure(marker) > width:
        return ""

    def abbreviated(length):
        if not middle:
            return line[:length] + marker
        head = length // 3
        tail = length - head
        return line[:head] + marker + (line[-tail:] if tail else "")

    low, high = 0, len(line) - 1
    while low < high:
        length = (low + high + 1) // 2
        if measure(abbreviated(length)) <= width:
            low = length
        else:
            high = length - 1
    return abbreviated(low)


class FullTextHint:
    """Delayed, independent tooltip attached to a window or one of its children."""

    def __init__(self, widget, text, *, target=None):
        self._widget = widget
        self._text = text
        self._target = widget if target is None else target
        self._pending = None
        self._window = None
        self._position = None
        self._target.bind("<Enter>", self._enter, add="+")
        for event in ("<Leave>", "<Button-1>", "<MouseWheel>", "<Button-4>", "<Button-5>"):
            self._target.bind(event, self.hide, add="+")
        for event in ("<Unmap>", "<Destroy>"):
            tk.Misc.bind(widget, event, self.hide, add="+")

    def _enter(self, _event):
        self.hide()
        if self._text():
            self._pending = self._widget.after(400, self._show)

    def _show(self):
        self._pending = None
        text = self._text()
        if not text or not self._target.winfo_ismapped():
            return
        widget = self._widget
        owner = widget.winfo_toplevel()
        popup = tk.Toplevel(owner)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(owner)
        self._window = popup
        scale = widget._get_widget_scaling()
        label = tk.Label(
            popup, text=text, justify="left", anchor="w", bg=T.BG, fg=T.TEXT,
            padx=round(8 * scale), pady=round(5 * scale), relief="solid", borderwidth=1,
            wraplength=max(180, min(round(480 * scale), owner.winfo_width() - 24)),
            font=widget._apply_font_scaling(T.settings_font()),
        )
        label.pack()
        popup.update_idletasks()
        left, top = owner.winfo_rootx(), owner.winfo_rooty()
        x = widget.winfo_pointerx() + 12
        y = self._target.winfo_rooty() + self._target.winfo_height() + 5
        if y + popup.winfo_reqheight() > top + owner.winfo_height():
            y = self._target.winfo_rooty() - popup.winfo_reqheight() - 5
        x = max(left, min(x, left + owner.winfo_width() - popup.winfo_reqwidth()))
        popup.geometry(f"{x:+d}{max(top, y):+d}")
        popup.deiconify()
        self._position = self._target.winfo_rootx(), self._target.winfo_rooty()
        self._pending = widget.after(80, self._check_position)

    def _check_position(self):
        self._pending = None
        if (not self._target.winfo_ismapped()
                or self._position != (self._target.winfo_rootx(), self._target.winfo_rooty())):
            self.hide()
        elif self._window is not None:
            self._pending = self._widget.after(80, self._check_position)

    def hide(self, _event=None):
        if self._pending is not None:
            self._widget.after_cancel(self._pending)
            self._pending = None
        if self._window is not None:
            self._window.destroy()
            self._window = None


class OverflowText:
    """Keep full text separate from a CTk label or button's measured presentation."""

    def __init__(self, widget, *, middle=False, padding=6, set_display=None):
        self._widget = widget
        self._middle = middle
        self._padding = padding
        self._set_display = set_display or (lambda text: widget.configure(text=text))
        self._full = ""
        self._shown = ""
        self._font_spec = None
        self._font = None
        self._hint = FullTextHint(widget, lambda: self._full if self._shown != self._full else "")
        tk.Misc.bind(widget, "<Configure>", self._refresh, add="+")

    def set(self, text):
        changed = self._full != text
        if changed:
            self._hint.hide()
        self._full = text
        self._refresh(force=changed)

    def _refresh(self, _event=None, *, force=False):
        widget = self._widget
        width = widget.winfo_width()
        if width <= 1:
            return
        spec = widget._apply_font_scaling(widget.cget("font"))
        if spec != self._font_spec:
            self._font = tkfont.Font(root=widget, font=spec)
            self._font_spec = spec
        width -= widget._apply_widget_scaling(self._padding)
        shown = fit_text(self._full, width, self._font.measure, middle=self._middle)
        if force or shown != self._shown:
            self._hint.hide()
            self._shown = shown
            self._set_display(shown)
