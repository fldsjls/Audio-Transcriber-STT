"""Scrollbarless viewport for the application's native lists."""

import sys
import tkinter as tk
from weakref import WeakKeyDictionary, WeakSet

import customtkinter as ctk

from . import theme as T


def wheel_units(event):
    """Translate Tk mouse-wheel events to signed canvas scroll units."""
    if event.num == 4:
        return -1
    if event.num == 5:
        return 1
    if not event.delta:
        return 0
    if sys.platform == "darwin":
        return -event.delta
    steps = max(1, abs(event.delta) // 120)
    return -steps if event.delta > 0 else steps


class ScrollViewport(ctk.CTkFrame):
    """Grid a fixed viewport around its independently scrollable content."""

    def __init__(self, master, *, width=1, height=1, fg_color=T.BG, corner_radius=0, **kwargs):
        super().__init__(master, width=width, height=height, fg_color=fg_color,
                         corner_radius=corner_radius, **kwargs)
        self.grid_propagate(False)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._actions = WeakKeyDictionary()
        self._controls = WeakSet()
        self._press = None
        self._dragging = False
        self._tag = f"ScrollGestures{self._w}"

        self._scroll_canvas = tk.Canvas(
            self, width=1, height=1, highlightthickness=0, bd=0,
            bg=self._canvas_color(), yscrollincrement=1,
        )
        self._scroll_canvas.grid(row=0, column=0, sticky="nsew")
        self._inset_scroll_canvas()
        self.content = ctk.CTkFrame(self._scroll_canvas, fg_color=fg_color, corner_radius=0)
        self.content.grid_columnconfigure(0, weight=1)
        self._content_id = self._scroll_canvas.create_window(0, 0, anchor="nw", window=self.content)
        self._scroll_canvas.bind("<Configure>", self._size_content)
        tk.Misc.bind(self.content, "<Configure>", self._size_region, add="+")

        bindings = {
            "<MouseWheel>": self._wheel,
            "<Button-4>": self._wheel,
            "<Button-5>": self._wheel,
            "<ButtonPress-1>": self._start_drag,
            "<B1-Motion>": self._move_drag,
            "<ButtonRelease-1>": self._end_drag,
        }
        self._binding_ids = {
            sequence: self.bind_class(self._tag, sequence, callback)
            for sequence, callback in bindings.items()
        }
        self._register_target(self._scroll_canvas)
        self.bind_row(self.content)

    def _canvas_color(self):
        color = self.cget("fg_color")
        return self._apply_appearance_mode(self.cget("bg_color") if color == "transparent" else color)

    def _inset_scroll_canvas(self):
        inset = max(self.cget("border_width"), self.cget("corner_radius") / 2)
        pixels = round(self._apply_widget_scaling(inset))
        self._scroll_canvas.grid_configure(padx=pixels, pady=pixels)

    def _set_scaling(self, *args, **kwargs):
        super()._set_scaling(*args, **kwargs)
        if hasattr(self, "_scroll_canvas"):
            self._inset_scroll_canvas()

    def _set_appearance_mode(self, mode_string):
        super()._set_appearance_mode(mode_string)
        if hasattr(self, "_scroll_canvas"):
            self._scroll_canvas.configure(bg=self._canvas_color())

    def _register_target(self, widget, action=None, protected=False):
        tags = widget.bindtags()
        if self._tag not in tags:
            widget.bindtags((self._tag, *tags))
        if protected:
            self._controls.add(widget)
            self._actions.pop(widget, None)
        else:
            self._controls.discard(widget)
            if action is not None:
                self._actions[widget] = action
            else:
                self._actions.pop(widget, None)

    def bind_row(self, row, command=None, *, exclude=(), with_state=False):
        """Bind a rendered row's children, deferring its action until release.

        Excluded controls keep their native click behavior while still routing
        mouse-wheel events to this viewport. Request with_state to receive
        the modifier flags from the original button press.
        """
        controls = set(exclude)
        action = (command, with_state) if command is not None else None

        def register(widget, protected=False):
            protected = protected or widget in controls
            self._register_target(widget, action, protected)
            # CustomTkinter hides its drawing canvas, which still receives pointer events.
            for child in tk.Misc.winfo_children(widget):
                register(child, protected)

        register(row)

    def _size_content(self, event):
        self._scroll_canvas.itemconfigure(self._content_id, width=event.width)
        self._size_region()

    def _size_region(self, _event=None):
        canvas = self._scroll_canvas
        height = max(self.content.winfo_height(), canvas.winfo_height())
        canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), height))

    def scroll_to_top(self):
        self._scroll_canvas.yview_moveto(0)

    def _wheel(self, event):
        units = wheel_units(event)
        if units and self._scroll_canvas.yview() != (0.0, 1.0):
            distance = round(self._apply_widget_scaling(28))
            self._scroll_canvas.yview_scroll(units * distance, "units")
        return "break"

    def _start_drag(self, event):
        self._press = None
        self._dragging = False
        if event.widget in self._controls:
            return None
        self._scroll_canvas.focus_set()
        self._press = event.x_root, event.y_root, event.widget, event.state
        self._scroll_canvas.scan_mark(0, event.y_root)
        return "break"

    def _movement_exceeds_threshold(self, event):
        x, y, _, _ = self._press
        distance = max(abs(event.x_root - x), abs(event.y_root - y))
        return distance >= self._apply_widget_scaling(5)

    def _move_drag(self, event):
        if self._press is None:
            return None
        self._dragging = self._dragging or self._movement_exceeds_threshold(event)
        if self._dragging:
            self._scroll_canvas.scan_dragto(0, event.y_root, gain=1)
        return "break"

    def _end_drag(self, event):
        if self._press is None:
            return None
        _, _, widget, state = self._press
        clicked = not self._dragging and not self._movement_exceeds_threshold(event)
        self._press = None
        if clicked and widget.winfo_exists():
            target = self.winfo_containing(event.x_root, event.y_root)
            action = self._actions.get(widget)
            if action is not None and target is not None and self._actions.get(target) is action:
                command, with_state = action
                if with_state:
                    command(state)
                else:
                    command()
        return "break"

    def destroy(self):
        for sequence, callback_id in self._binding_ids.items():
            self.unbind_class(self._tag, sequence)
            self._root().deletecommand(callback_id)
        super().destroy()
