"""Native dialogs and shared controls for project course-style skills."""

from collections import Counter
from difflib import unified_diff
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
import webbrowser

import customtkinter as ctk

from . import theme as T
from .widgets import danger_button, ghost_button, option_menu, primary_button


_MODES = {"从空白新建": "new", "以现有 Skill 另存": "copy", "修改原 Skill": "edit"}
_NO_STYLES = "暂无体裁风格"


def style_labels(styles):
    styles = list(styles)
    counts = Counter(style["title"] for style in styles)
    return {
        (style["title"] if counts[style["title"]] == 1 else f"{style['title']} · {style['id']}"): style["id"]
        for style in styles
    }


def style_menu(parent, labels, variable, font, *, width, command=None):
    menu = option_menu(parent, list(labels) or [_NO_STYLES], variable, width=width,
                       height=32, command=command, dynamic_resizing=False)
    menu.configure(font=font, dropdown_font=font)
    return menu


def open_in_browser(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path.name)
    if not webbrowser.open(path.as_uri(), new=2):
        raise OSError("无法打开本地预览。")


def _style_source(style):
    guidance = style.get("skill_md") or style["instructions"]
    theme = json.dumps(style["theme"], ensure_ascii=False, sort_keys=True, indent=2)
    return f"SKILL.md\n{guidance.strip()}\n\nstyle.json\n{theme}\n"


class CourseStyleDialog(ctk.CTkToplevel):
    def __init__(self, parent, project_root, style_id, font, *, on_draft, on_cancel, on_saved):
        super().__init__(parent)
        self.title("管理体裁风格")
        self.geometry("670x570")
        self.minsize(580, 500)
        self.configure(fg_color=T.BG)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self._close)

        self._project_root = project_root
        self._on_draft = on_draft
        self._on_cancel = on_cancel
        self._on_saved = on_saved
        self._font = font
        self._busy = False
        self._pending = False
        self._base = None
        self._draft = None
        self._styles = {}
        self._labels = {}
        self._preview_dir = None
        self._preview_count = 0

        self._build()
        self._refresh_styles(style_id)
        self._sync_controls()

    def _label(self, parent, text, *, tone=T.TEXT_MUTED):
        return ctk.CTkLabel(parent, text=text, text_color=tone, font=self._font(12),
                            anchor="w", justify="left")

    def _textbox(self, parent, *, height):
        return ctk.CTkTextbox(parent, height=height, fg_color=T.BG, text_color=T.TEXT,
                              font=self._font(12), wrap="char", border_width=1,
                              border_color=T.BORDER, corner_radius=T.RADIUS,
                              scrollbar_button_color=T.BORDER, scrollbar_button_hover_color=T.BORDER_HOV)

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(4, weight=1)
        self._mode = tk.StringVar(master=self, value="以现有 Skill 另存")
        modes = ctk.CTkSegmentedButton(
            self, values=list(_MODES), variable=self._mode, command=self._reset_draft,
            font=self._font(12), fg_color=T.BG_SUBTLE, selected_color=T.BG_CARD,
            selected_hover_color=T.BORDER, unselected_color=T.BG,
            unselected_hover_color=T.BG_CARD, text_color=T.TEXT,
        )
        modes.grid(row=0, column=0, sticky="ew", padx=T.PAD, pady=(T.PAD, T.GAP))
        self._mode_control = modes

        controls = ctk.CTkFrame(self, fg_color="transparent")
        controls.grid(row=1, column=0, sticky="ew", padx=T.PAD, pady=(0, T.GAP))
        controls.grid_columnconfigure(1, weight=1)
        self._label(controls, "基于 Skill").grid(row=0, column=0, padx=(0, 8))
        self._base_name = tk.StringVar(master=self)
        self._base_menu = style_menu(controls, [], self._base_name, self._font(12),
                                     width=270, command=self._reset_draft)
        self._base_menu.grid(row=0, column=1, sticky="ew")
        self._restore = ghost_button(controls, "恢复上一版", self._restore_style,
                                     height=32, width=86, font=self._font(12))
        self._restore.grid(row=0, column=2, padx=(8, 0))

        self._label(self, "体裁风格要求").grid(row=2, column=0, sticky="w", padx=T.PAD)
        self._request = self._textbox(self, height=73)
        self._request.grid(row=3, column=0, sticky="ew", padx=T.PAD, pady=(3, T.GAP))

        details = ctk.CTkFrame(self, fg_color="transparent")
        details.grid(row=4, column=0, sticky="nsew", padx=T.PAD)
        details.grid_columnconfigure(0, weight=1)
        details.grid_rowconfigure(1, weight=1)
        self._label(details, "草稿差异").grid(row=0, column=0, sticky="w")
        self._diff = self._textbox(details, height=150)
        self._diff.grid(row=1, column=0, sticky="nsew", pady=(3, 0))
        self._diff.configure(state="disabled")

        self._status = self._label(self, "", tone=T.TEXT_MUTED)
        self._status.grid(row=5, column=0, sticky="ew", padx=T.PAD, pady=(4, 0))
        self.bind("<Configure>", self._wrap_status)
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=6, column=0, sticky="ew", padx=T.PAD, pady=(4, T.PAD))
        actions.grid_columnconfigure(2, weight=1)
        self._preview = ghost_button(actions, "预览版式", self._show_preview,
                                     height=34, width=80, font=self._font(12))
        self._preview.grid(row=0, column=0, padx=(0, 6))
        self._discard = ghost_button(actions, "放弃草稿", self._reset_draft,
                                     height=34, width=80, font=self._font(12))
        self._discard.grid(row=0, column=1, padx=(0, 6))
        self._cancel = danger_button(actions, "取消起草", self._on_cancel,
                                     height=34, width=80, font=self._font(12))
        self._cancel.grid(row=0, column=3, padx=(0, 6))
        self._submit = primary_button(actions, "起草 Skill", self._submit_action,
                                       height=34, width=90, font=self._font(13, "bold"))
        self._submit.grid(row=0, column=4)

    def _wrap_status(self, event):
        if event.widget is self:
            self._status.configure(wraplength=max(240, int(event.width / self._get_window_scaling()) - 36))

    def _refresh_styles(self, selected_id):
        from core.course.styles import list_styles

        try:
            self._styles = {style["id"]: style for style in list_styles(self._project_root)}
        except (OSError, ValueError) as exc:
            self._styles = {}
            self._show_status(f"读取体裁风格失败。{exc}", T.ERR)
        self._labels = style_labels(self._styles.values())
        self._base_menu.configure(values=list(self._labels) or [_NO_STYLES])
        label = next((label for label, style_id in self._labels.items() if style_id == selected_id), None)
        self._base_name.set(label or next(iter(self._labels), _NO_STYLES))
        if not self._labels:
            self._mode.set("从空白新建")

    def _selected_style(self):
        return self._styles.get(self._labels.get(self._base_name.get()))

    def _show_status(self, message, color=T.TEXT_MUTED):
        self._status.configure(text=message, text_color=color)

    def _show_diff(self, text):
        self._diff.configure(state="normal")
        self._diff.delete("1.0", "end")
        self._diff.insert("1.0", text)
        self._diff.configure(state="disabled")

    def _reset_draft(self, _value=None):
        self._draft = None
        self._base = None
        self._show_diff("")
        self._show_status("")
        self._sync_controls()

    def _submit_action(self):
        if self._busy:
            return
        if self._draft is not None:
            self._save()
            return
        request = self._request.get("1.0", "end-1c").strip()
        if not request:
            self._show_status("请填写讲解深度、表达方式或跟随 Skill 时使用的视觉版式。", T.ERR)
            self._request.focus_set()
            return
        mode = _MODES[self._mode.get()]
        self._base = None if mode == "new" else self._selected_style()
        if mode != "new" and self._base is None:
            self._show_status("请选择要参考的体裁风格。", T.ERR)
            return
        self._pending = True
        self.set_busy(True, "正在起草体裁风格…")
        try:
            self._on_draft(request, mode, self._base["id"] if self._base else None)
        except (OSError, ValueError, RuntimeError) as exc:
            self.set_error(str(exc))

    def set_draft(self, draft):
        self._pending = False
        self._busy = False
        self._draft = draft
        base = self._base
        if base is not None and draft.get("base_skill_md"):
            base = {**base, "skill_md": draft["base_skill_md"], "theme": draft.get("base_theme") or base["theme"]}
        before = _style_source(base).splitlines() if base else []
        after = _style_source(draft).splitlines()
        diff = "\n".join(unified_diff(before, after, fromfile="原 Skill", tofile="草稿", lineterm=""))
        self._show_diff(diff or "草稿与原 Skill 内容一致。")
        self._show_status(f"「{draft['title']}」已起草，可以预览并保存。", T.OK)
        self._sync_controls()

    def set_error(self, message):
        self._pending = False
        self._busy = False
        self._show_status(message, T.ERR)
        self._sync_controls()

    def set_busy(self, busy, stage=None):
        self._busy = busy
        if self._pending:
            if stage:
                self._show_status(stage)
            elif not busy:
                self._show_status("")
            if not busy:
                self._pending = False
        self._sync_controls()

    def _sync_controls(self):
        state = "disabled" if self._busy else "normal"
        mode = _MODES[self._mode.get()]
        selected = self._selected_style()
        self._mode_control.configure(state=state)
        self._base_menu.configure(state=state if mode != "new" and self._labels else "disabled")
        self._request.configure(state=state)
        self._restore.configure(state=state if selected and self._draft is None and mode != "new" else "disabled")
        preview = self._draft or (selected if mode != "new" else None)
        self._preview.configure(state=state if preview else "disabled")
        self._discard.configure(state=state if self._draft else "disabled")
        self._submit.configure(text="保存 Skill" if self._draft else "起草 Skill", state=state)
        if self._busy and self._pending:
            self._cancel.grid()
        else:
            self._cancel.grid_remove()

    def _show_preview(self):
        from core.course.presentation import style_preview_html

        style = self._draft or self._selected_style()
        if not style:
            return
        try:
            if self._preview_dir is None:
                self._preview_dir = TemporaryDirectory(prefix="course-style-preview-", ignore_cleanup_errors=True)
            self._preview_count += 1
            path = Path(self._preview_dir.name) / f"preview-{self._preview_count}.html"
            path.write_text(style_preview_html(style), encoding="utf-8")
            open_in_browser(path)
        except (OSError, ValueError) as exc:
            self._show_status(f"无法预览版式。{exc}", T.ERR)

    def _save(self):
        from core.course.styles import save_style

        try:
            style = save_style(self._project_root, self._draft)
        except (OSError, ValueError, RuntimeError) as exc:
            self._show_status(f"保存体裁风格失败。{exc}", T.ERR)
            return
        self._mode.set("修改原 Skill")
        self._reset_draft()
        self._refresh_styles(style["id"])
        self._show_status(f"已保存「{style['title']}」。", T.OK)
        self._sync_controls()
        self._on_saved(style["id"])

    def _restore_style(self):
        from core.course.styles import restore_style

        style = self._selected_style()
        if not style:
            return
        try:
            restored = restore_style(self._project_root, style["id"])
        except (OSError, ValueError, RuntimeError) as exc:
            self._show_status(f"无法恢复上一版。{exc}", T.ERR)
            return
        self._refresh_styles(restored["id"])
        self._show_status(f"已恢复「{restored['title']}」的上一版。", T.OK)
        self._on_saved(restored["id"])

    def _close(self):
        if self._busy and self._pending:
            self._on_cancel()
        self.destroy()

    def destroy(self):
        if self._preview_dir is not None:
            self._preview_dir.cleanup()
        super().destroy()
