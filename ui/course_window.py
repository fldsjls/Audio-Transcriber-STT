"""Native course evidence workspace. The app owns job and source lifetimes."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageTk

from core.course.timeline import search_evidence
from core.media_meta import frame_at_with_time
from . import mdview, theme as T
from .course_styles import CourseStyleDialog, open_in_browser, style_labels, style_menu
from .widgets import danger_button, ghost_button, primary_button


_TIME_LINK = re.compile(r"\[(\d{1,3}(?::\d{2}){1,2}(?:[.,]\d{1,3})?)\]")
_SCREENSHOT_LINK = re.compile(r" \[截图\]\([^\n)]+\)|^!\[配图 [^\n\]]+\]\([^\n)]+\)\n?", re.MULTILINE)
_OCR_STATUS = {
    "ready": "OCR 已完成",
    "partial": "部分画面未识别",
    "unavailable": "OCR 未启用，可使用字幕和截图",
    "disabled": "OCR 未启用，可使用字幕和截图",
}
_RESULT_TABS = {"notes": "笔记", "keypoints": "要点", "questions": "自测题"}


def _timestamp(seconds, *, precise=True):
    millis = max(0, round(float(seconds) * 1000))
    total, fraction = divmod(millis, 1000)
    hours, rest = divmod(total, 3600)
    minutes, whole = divmod(rest, 60)
    clock = f"{hours:d}:{minutes:02d}:{whole:02d}" if hours else f"{minutes:02d}:{whole:02d}"
    return f"{clock}.{fraction:03d}" if precise else clock


def _seconds(clock):
    total = 0.0
    for part in clock.replace(",", ".").split(":"):
        total = total * 60 + float(part)
    return total


def _read_preview(video_path, seconds, candidate_path, *, cropped=False):
    if candidate_path:
        try:
            with Image.open(candidate_path) as image:
                return seconds, image.convert("RGB")
        except (OSError, ValueError):
            if cropped:
                return None
    return frame_at_with_time(video_path, seconds)


class _CourseTabs(ctk.CTkTabview):
    def set(self, name):
        # Use the same synchronous switch as a user click. The stock set schedules
        # a delayed hide that can hide the new pane during rapid timestamp jumps.
        if name != self.get():
            self._segmented_button.set(name)
            self._segmented_button_callback(name)


class CourseWindow(ctk.CTkToplevel):
    def __init__(self, parent, video_path, output_dir, subtitle_status, *,
                 on_prepare, on_generate, on_cancel, on_close, project_root=None,
                 on_style_draft=None, on_restyle=None, on_redraw=None):
        super().__init__(parent)
        self.title("中文课程笔记")
        self.geometry("960x660")
        self.minsize(620, 540)
        self.configure(fg_color=T.BG)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", on_close)

        self.video_path = Path(video_path)
        self.output_dir = Path(output_dir)
        self.subtitle_status = subtitle_status
        self._on_prepare = on_prepare
        self._on_generate = on_generate
        self._on_cancel = on_cancel
        self._project_root = project_root
        self._on_style_draft = on_style_draft
        self._on_restyle = on_restyle
        self._on_redraw = on_redraw
        self._style_dialog = None
        self._style_labels = {}
        self._style_revisions = {}
        self._style_compact = None
        self._timeline = None
        self._frames = {}
        self._segments = []
        self._selected = {}
        self._crop_paths = {}
        self._selection_boxes = {}
        self._result = None
        self._result_selection = None
        self._result_boxes = {}
        self._srt_path = None
        self._subtitle_dirty = False
        self._busy = False
        self._closing = False
        self._indeterminate = False
        self._preview_future = None
        self._preview_poll = None
        self._resize_job = None
        self._resize_image_job = None
        self._search_job = None
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="course-preview")
        self._preview_frame = None
        self._preview_seconds = 0.0
        self._raw_image = None
        self._display_image = None
        self._thumbnail_images = {}
        self._narrow = None
        self._zoom_window = None
        # Keep the global type scheme. Resolve a local CJK face for course UI text.
        self._face = T._first_installed(("Microsoft YaHei UI", "PingFang SC",
                                         "Noto Sans CJK SC", "WenQuanYi Micro Hei"),
                                        T._pick_font_family())
        self._build()
        if self._project_root is not None:
            self._refresh_styles()
        self.bind("<Configure>", self._schedule_layout)
        self._sync_controls()

    def _font(self, size=13, weight="normal"):
        return ctk.CTkFont(family=self._face, size=size, weight=weight)

    def _label(self, parent, text="", *, tone=T.TEXT, font=None, **kw):
        return ctk.CTkLabel(parent, text=text, font=font or self._font(),
                            text_color=tone, anchor="w", justify="left", **kw)

    def _entry(self, parent, *, placeholder, variable, width=140):
        return ctk.CTkEntry(parent, placeholder_text=placeholder, textvariable=variable,
                            font=self._font(12), width=width, height=32, fg_color=T.BG,
                            border_color=T.BORDER, border_width=1,
                            corner_radius=T.RADIUS_BTN, text_color=T.TEXT,
                            placeholder_text_color=T.TEXT_MUTED)

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=T.PAD, pady=(T.PAD, T.GAP))
        header.grid_columnconfigure(0, weight=1)
        self._source_label = self._label(header, self.video_path.name, font=self._font(16, "bold"))
        self._source_label.grid(row=0, column=0, sticky="ew")
        self._stage_label = self._label(header, "等待准备", tone=T.TEXT_MUTED,
                                        font=self._font(12), height=20)
        self._stage_label.grid(row=1, column=0, sticky="ew", pady=(3, 5))
        self._progress = ctk.CTkProgressBar(header, height=2, corner_radius=0,
                                           progress_color=T.OK, fg_color=T.BORDER)
        self._progress.set(0)
        self._progress.grid(row=2, column=0, sticky="ew")

        subtitle_row = ctk.CTkFrame(self, fg_color="transparent")
        subtitle_row.grid(row=1, column=0, sticky="ew", padx=T.PAD, pady=(0, T.GAP))
        subtitle_row.grid_columnconfigure(3, weight=1)
        self._import_button = ghost_button(subtitle_row, "导入 SRT", self._import_srt,
                                           height=32, font=self._font(12))
        self._import_button.grid(row=0, column=0, sticky="w", padx=(0, T.GAP))
        self._clear_srt_button = ghost_button(subtitle_row, "清除", self._clear_srt,
                                              height=32, width=56, font=self._font(12))
        self._clear_srt_button.grid(row=0, column=1, padx=(0, T.GAP))
        self._prepare_again_button = ghost_button(subtitle_row, "重新准备", self._prepare_again,
                                                  height=32, width=78, font=self._font(12))
        self._prepare_again_button.grid(row=0, column=2, padx=(0, T.GAP))
        self._subtitle_label = self._label(subtitle_row, self.subtitle_status, tone=T.TEXT_MUTED,
                                           font=self._font(12))
        self._subtitle_label.grid(row=0, column=3, sticky="ew")

        self._tabs = _CourseTabs(
            self, fg_color=T.BG, border_width=1, border_color=T.BORDER,
            corner_radius=T.RADIUS, segmented_button_fg_color=T.BG_SUBTLE,
            segmented_button_selected_color=T.BG, segmented_button_selected_hover_color=T.BG,
            segmented_button_unselected_color=T.BG_SUBTLE,
            segmented_button_unselected_hover_color=T.BG_CARD, text_color=T.TEXT,
        )
        self._tabs.grid(row=2, column=0, sticky="nsew", padx=T.PAD)
        evidence = self._tabs.add("证据")
        self._build_evidence(evidence)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        self._footer = footer
        footer.grid(row=3, column=0, sticky="ew", padx=T.PAD, pady=(T.GAP, T.PAD))
        footer.grid_columnconfigure(0, weight=1)
        self._footer_info = self._label(footer, tone=T.TEXT_MUTED, font=self._font(12), height=18)
        self._footer_info.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        model_row = ctk.CTkFrame(footer, fg_color="transparent")
        self._model_row = model_row
        if self._project_root is not None:
            self._build_style_controls(footer)
            footer.bind("<Configure>", self._schedule_layout)
        else:
            model_row.grid(row=1, column=0, sticky="w")
        self._label(model_row, "Codex 模型", tone=T.TEXT_MUTED, font=self._font(12)).grid(
            row=0, column=0, padx=(0, 6))
        self._model_text = tk.StringVar(master=self)
        self._model_entry = self._entry(model_row, placeholder="可选", variable=self._model_text, width=118)
        self._model_entry.grid(row=0, column=1, sticky="w")
        actions = ctk.CTkFrame(footer, fg_color="transparent")
        self._course_actions = actions
        if self._project_root is not None:
            self._result_actions = ctk.CTkFrame(footer, fg_color="transparent")
            self._build_style_results(self._result_actions)
        else:
            actions.grid(row=1, column=1, sticky="e")
        self._open_button = ghost_button(actions, "打开目录", self._open_output,
                                         height=34, width=72, font=self._font(12))
        self._open_button.grid(row=0, column=0, padx=(0, 6))
        self._save_button = ghost_button(actions, "导出 CSV", self._save_csv,
                                         height=34, width=76, font=self._font(12))
        self._save_button.grid(row=0, column=1, padx=(0, 6))
        self._cancel_button = danger_button(actions, "取消", self._on_cancel,
                                             height=34, width=58, font=self._font(12, "bold"))
        self._cancel_button.grid(row=0, column=2, padx=(0, 6))
        self._main_button = primary_button(actions, "准备证据", self._run_action,
                                           height=34, width=92, font=self._font(13, "bold"))
        self._main_button.grid(row=0, column=3)
        if self._project_root is not None:
            self._layout_style_actions(960)

    def _build_style_controls(self, footer):
        from core.course.diagrams import DEFAULT_DIAGRAM_TYPE, DIAGRAM_TYPES
        from core.course.styles import LAYOUT_CHOICES

        style_bar = ctk.CTkFrame(footer, fg_color="transparent")
        self._style_bar = style_bar
        self._diagram_choices = DIAGRAM_TYPES
        self._diagram_name = tk.StringVar(master=self, value=DIAGRAM_TYPES[DEFAULT_DIAGRAM_TYPE])
        self._label(style_bar, "思维结构", tone=T.TEXT_MUTED, font=self._font(12)).grid(
            row=0, column=0, padx=(0, 4))
        self._diagram_select = style_menu(style_bar, DIAGRAM_TYPES.values(), self._diagram_name,
                                          self._font(12), width=82, command=self._settings_changed)
        self._diagram_select.grid(row=0, column=1, padx=(0, 8))
        self._label(style_bar, "体裁风格", tone=T.TEXT_MUTED, font=self._font(12)).grid(
            row=0, column=2, padx=(0, 4))
        self._style_name = tk.StringVar(master=self)
        self._style_select = style_menu(style_bar, [], self._style_name, self._font(12),
                                         width=110, command=self._settings_changed)
        self._style_select.grid(row=0, column=3, padx=(0, 8))
        self._label(style_bar, "视觉版式", tone=T.TEXT_MUTED, font=self._font(12)).grid(
            row=0, column=4, padx=(0, 4))
        self._layout_choices = LAYOUT_CHOICES
        self._layout_name = tk.StringVar(master=self, value=LAYOUT_CHOICES["reading"])
        self._layout_select = style_menu(style_bar, LAYOUT_CHOICES.values(), self._layout_name,
                                         self._font(12), width=96, command=self._settings_changed)
        self._layout_select.grid(row=0, column=5, padx=(0, 8))
        self._manage_styles = ghost_button(style_bar, "管理 Skill", self._show_style_dialog,
                                           height=32, width=82, font=self._font(12))
        self._manage_styles.grid(row=0, column=6)

    def _build_style_results(self, actions):
        self._open_html = ghost_button(actions, "打开 HTML", lambda: self._open_artifact("html"),
                                       height=34, width=82, font=self._font(12))
        self._open_svg = ghost_button(actions, "打开导图", lambda: self._open_artifact("svg"),
                                      height=34, width=76, font=self._font(12))
        self._redraw = ghost_button(actions, "更新导图", self._run_redraw,
                                     height=34, width=76, font=self._font(12))
        self._re_layout = ghost_button(actions, "重新排版", self._run_relayout,
                                       height=34, width=76, font=self._font(12))
        self._open_html.grid(row=0, column=0, padx=(0, 6))
        self._open_svg.grid(row=0, column=1, padx=(0, 6))
        self._redraw.grid(row=0, column=2, padx=(0, 6))
        self._re_layout.grid(row=0, column=3)

    def _layout_style_actions(self, width):
        compact = width < 825
        if compact == self._style_compact:
            return
        self._style_compact = compact
        self._style_bar.grid(row=1, column=0, columnspan=2 if compact else 1,
                             sticky="w", pady=(0, 6))
        self._model_row.grid(row=2 if compact else 1, column=1,
                             sticky="e", pady=(0, 6))
        self._result_actions.grid(row=2, column=0, sticky="w", pady=(0, 6) if compact else 0)
        self._course_actions.grid(row=3 if compact else 2, column=0 if compact else 1,
                                  columnspan=2 if compact else 1, sticky="e")
        if not self._result_action_buttons():
            self._result_actions.grid_remove()

    def _refresh_styles(self, selected_id=None):
        from core.course.styles import DEFAULT_STYLE_ID, list_styles

        selected_id = selected_id or self._style_labels.get(self._style_name.get()) or DEFAULT_STYLE_ID
        try:
            styles = list_styles(self._project_root)
            self._style_labels = style_labels(styles)
            self._style_revisions = {style["id"]: style["revision"] for style in styles}
        except (OSError, ValueError) as exc:
            self._style_labels = {}
            self._style_revisions = {}
            self._stage_label.configure(text=f"读取体裁风格失败。{exc}", text_color=T.ERR)
        self._style_select.configure(values=list(self._style_labels) or ["暂无体裁风格"])
        label = next((label for label, style_id in self._style_labels.items() if style_id == selected_id), None)
        self._style_name.set(label or next(iter(self._style_labels), "暂无体裁风格"))
        self._sync_controls()

    def _settings_changed(self, _value):
        self._sync_controls()

    def _diagram_id(self):
        label = self._diagram_name.get()
        return next((kind for kind, name in self._diagram_choices.items() if name == label), "tree")

    def _layout_id(self):
        label = self._layout_name.get()
        return next((layout for layout, display in self._layout_choices.items() if display == label), "follow")

    def _show_style_dialog(self):
        if self._style_dialog is not None and self._style_dialog.winfo_exists():
            self._style_dialog.lift()
            self._style_dialog.focus_set()
            return
        self._style_dialog = CourseStyleDialog(
            self, self._project_root, self._style_labels.get(self._style_name.get()), self._font,
            on_draft=self._request_style_draft, on_cancel=self._on_cancel, on_saved=self._refresh_styles,
        )

    def _request_style_draft(self, request, mode, base_id):
        self._on_style_draft(request, mode, base_id, self._model_text.get().strip() or None)

    def set_style_draft(self, draft):
        if self._style_dialog is not None and self._style_dialog.winfo_exists():
            self._style_dialog.set_draft(draft)

    def set_style_error(self, message):
        if self._style_dialog is not None and self._style_dialog.winfo_exists():
            self._style_dialog.set_error(message)
        else:
            self.set_error(message)

    def _run_relayout(self):
        if not self._busy and self._result and self._on_restyle is not None:
            self._on_restyle(self._result, self._layout_id())

    def _has_current_units(self):
        return (self._result and self._result.get("can_regenerate_diagram")
                and self._timeline and not self._subtitle_dirty
                and self._result.get("course_id") == self._timeline["course_id"]
                and self._result.get("timeline_cache_key") in (None, self._timeline.get("cache_key")))

    def _can_redraw(self):
        return self._on_redraw is not None and self._has_current_units()

    def _run_redraw(self):
        if not self._busy and self._can_redraw() and self._diagram_id() != self._result.get("diagram_type"):
            self._on_redraw(self._result, self._diagram_id(), self._model_text.get().strip() or None,
                            self._layout_id())

    def _same_result_selection(self):
        return self._has_current_units() and self._result_selection == self._selected

    def _same_result_style(self, style_id):
        return (self._result.get("style_id") == style_id
                and self._result.get("style_revision") == self._style_revisions.get(style_id))

    def _result_update(self, style_id):
        if not self._same_result_selection() or not self._same_result_style(style_id):
            return None
        if self._diagram_id() != self._result.get("diagram_type"):
            return "redraw" if self._can_redraw() else None
        if self._on_restyle and self._layout_id() != self._result.get("layout"):
            return "restyle"
        return None

    def _build_evidence(self, evidence):
        evidence.grid_columnconfigure(0, weight=1)
        evidence.grid_rowconfigure(1, weight=1)
        search_row = ctk.CTkFrame(evidence, fg_color="transparent")
        search_row.grid(row=0, column=0, sticky="ew", pady=(0, T.GAP))
        search_row.grid_columnconfigure(1, weight=1)
        self._label(search_row, "搜索字幕和 OCR", tone=T.TEXT_MUTED, font=self._font(12)).grid(
            row=0, column=0, padx=(0, 8))
        self._query = tk.StringVar(master=self)
        self._search = self._entry(search_row, placeholder="搜索字幕和画面文字", variable=self._query)
        self._search.grid(row=0, column=1, sticky="ew")
        self._search.bind("<Return>", lambda _event: self._refresh_list())
        self._query_trace = self._query.trace_add("write", self._schedule_search)
        self._search_info = self._label(search_row, tone=T.TEXT_MUTED, font=self._font(12))
        self._search_info.grid(row=0, column=2, sticky="e", padx=(8, 0))

        self._evidence_body = ctk.CTkFrame(evidence, fg_color="transparent")
        self._evidence_body.grid(row=1, column=0, sticky="nsew")
        self._timeline_host = ctk.CTkFrame(self._evidence_body, width=278, height=102,
                                           fg_color="transparent")
        self._timeline_host.grid_propagate(False)
        self._timeline_host.grid_columnconfigure(0, weight=1)
        self._timeline_host.grid_rowconfigure(0, weight=1)
        self._timeline_list = ctk.CTkScrollableFrame(
            self._timeline_host, width=250, height=78, fg_color=T.BG,
            border_width=1, border_color=T.BORDER, corner_radius=T.RADIUS,
            scrollbar_button_color=T.BORDER, scrollbar_button_hover_color=T.BORDER_HOV,
        )
        self._timeline_list.grid_columnconfigure(0, weight=1)
        self._timeline_list.grid(row=0, column=0, sticky="nsew")

        self._preview = ctk.CTkFrame(self._evidence_body, fg_color=T.BG, corner_radius=T.RADIUS,
                                     border_width=1, border_color=T.BORDER)
        self._preview.grid_columnconfigure(0, weight=1)
        self._preview.grid_rowconfigure(0, weight=1)
        self._image_host = ctk.CTkFrame(self._preview, width=180, height=52,
                                        fg_color=T.BG_SUBTLE, corner_radius=T.RADIUS)
        self._image_host.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 4))
        self._image_host.bind("<Configure>", self._schedule_image_resize)
        self._image_label = ctk.CTkLabel(self._image_host, text="准备证据后可查看画面",
                                         font=self._font(12), text_color=T.TEXT_MUTED,
                                         fg_color=T.BG_SUBTLE, corner_radius=T.RADIUS)
        self._image_label.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._image_label.bind("<Button-1>", lambda _event: self._show_large())
        self._time_label = self._label(self._preview, font=T.mono(11), tone=T.TEXT_MUTED, height=20)
        self._time_label.grid(row=1, column=0, sticky="ew", padx=10)
        preview_actions = ctk.CTkFrame(self._preview, fg_color="transparent")
        preview_actions.grid(row=2, column=0, sticky="w", padx=10, pady=(4, 4))
        self._toggle_frame = ghost_button(preview_actions, "选用此帧", self._toggle_active,
                                          height=30, width=76, font=self._font(12))
        self._toggle_frame.grid(row=0, column=0, padx=(0, 6))
        self._crop_button = ghost_button(preview_actions, "替换裁图", self._replace_crop,
                                          height=30, width=76, font=self._font(12))
        self._crop_button.grid(row=0, column=1, padx=(0, 6))
        self._zoom_button = ghost_button(preview_actions, "放大查看", self._show_large,
                                          height=30, width=76, font=self._font(12))
        self._zoom_button.grid(row=0, column=2)
        self._context = ctk.CTkTextbox(self._preview, fg_color=T.BG, text_color=T.TEXT,
                                       font=self._font(12), wrap="char", height=84,
                                       border_width=0, scrollbar_button_color=T.BORDER,
                                       scrollbar_button_hover_color=T.BORDER_HOV)
        self._context.grid(row=3, column=0, sticky="ew", padx=6, pady=(0, 6))
        self._context.configure(state="disabled")
        self._refresh_list()
        self._layout_evidence(960)

    def _schedule_layout(self, event):
        if not self._closing and event.widget in (self, self._footer) and self._resize_job is None:
            self._resize_job = self.after_idle(self._apply_layout)

    def _apply_layout(self):
        self._resize_job = None
        if self._closing:
            return
        width = self.winfo_width() / self._get_window_scaling()
        self._source_label.configure(wraplength=max(200, int(width) - 36))
        self._stage_label.configure(wraplength=max(230, int(width) - 36))
        self._subtitle_label.configure(wraplength=max(210, int(width) - 284))
        self._footer_info.configure(wraplength=max(260, int(width) - 36))
        self._layout_evidence(width)
        if self._project_root is not None:
            self._layout_style_actions(self.winfo_width() / self._style_bar._get_widget_scaling())

    def _schedule_image_resize(self, _event):
        if not self._closing and self._resize_image_job is None:
            self._resize_image_job = self.after_idle(self._apply_image_resize)

    def _apply_image_resize(self):
        self._resize_image_job = None
        if not self._closing:
            self._refresh_image()

    def _layout_evidence(self, width):
        narrow = width < 790
        if narrow == self._narrow:
            return
        self._narrow = narrow
        body = self._evidence_body
        body.grid_columnconfigure(0, weight=1 if narrow else 0)
        body.grid_columnconfigure(1, weight=0 if narrow else 1)
        body.grid_rowconfigure(0, weight=0 if narrow else 1)
        body.grid_rowconfigure(1, weight=1 if narrow else 0)
        self._timeline_host.configure(height=72 if narrow else 102)
        self._context.configure(height=38 if narrow else 84)
        if narrow:
            self._timeline_host.grid(row=0, column=0, sticky="ew", padx=0, pady=(0, T.GAP))
            self._preview.grid(row=1, column=0, sticky="nsew")
        else:
            self._timeline_host.grid(row=0, column=0, sticky="nsew", padx=(0, T.GAP), pady=0)
            self._preview.grid(row=0, column=1, sticky="nsew")

    def _clear_srt(self):
        self._srt_path = None
        self._subtitle_dirty = bool(self._timeline)
        self._subtitle_label.configure(text=self.subtitle_status)
        self._sync_controls()

    def _import_srt(self):
        chosen = filedialog.askopenfilename(parent=self, title="选择同一视频的 SRT",
                                             filetypes=[("SRT 字幕", "*.srt")])
        if chosen:
            self._srt_path = str(Path(chosen).resolve())
            self._subtitle_dirty = bool(self._timeline)
            self._subtitle_label.configure(text=Path(chosen).name)
            self._sync_controls()

    def _run_action(self):
        if self._busy:
            return
        if not self._timeline or self._subtitle_dirty:
            self._prepare_again()
        else:
            selected = dict(self._selected)
            model = self._model_text.get().strip() or None
            if self._project_root is None:
                self._on_generate(selected, model)
            elif style_id := self._style_labels.get(self._style_name.get()):
                action = self._result_update(style_id)
                if action == "redraw":
                    self._run_redraw()
                elif action == "restyle":
                    self._run_relayout()
                else:
                    options = {}
                    if self._same_result_selection() and not self._same_result_style(style_id):
                        options["reuse_result"] = self._result
                    self._on_generate(selected, model, style_id, self._layout_id(), self._diagram_id(), **options)

    def _prepare_again(self):
        if not self._busy:
            self._on_prepare(self._srt_path)

    def set_busy(self, busy, stage=None, fraction=None):
        self._busy = busy
        if self._style_dialog is not None and self._style_dialog.winfo_exists():
            self._style_dialog.set_busy(busy, stage)
        if stage is not None:
            self._stage_label.configure(text=stage, text_color=T.TEXT_MUTED)
        if busy and fraction is None:
            if not self._indeterminate:
                self._progress.configure(mode="indeterminate")
                self._progress.start()
                self._indeterminate = True
        else:
            if self._indeterminate:
                self._progress.stop()
                self._progress.configure(mode="determinate")
                self._indeterminate = False
            if fraction is not None:
                self._progress.set(min(1.0, max(0.0, fraction)))
        self._sync_controls()

    def set_error(self, message):
        self.set_busy(False, fraction=0)
        self._stage_label.configure(text=str(message), text_color=T.ERR)

    def set_timeline(self, timeline):
        if self._timeline and self._timeline.get("cache_key") != timeline.get("cache_key"):
            self._result_selection = None
        self._timeline = timeline
        self._frames = {f["id"]: f for f in timeline["frames"]}
        self._segments = timeline["segments"]
        self._selected = {name: None for name in timeline["recommended_frame_ids"] if name in self._frames}
        self._crop_paths.clear()
        self._thumbnail_images.clear()
        self._subtitle_dirty = False
        self._preview_frame = None
        self._query.set("")
        self._refresh_list()
        self._tabs.set("证据")
        self._stage_label.configure(text="证据已准备", text_color=T.OK)
        if self._frames:
            first_id = next(iter(self._selected or self._frames))
            self._seek_frame(first_id)
        else:
            self.seek(0.0)
        self._sync_controls()

    def _schedule_search(self, *_args):
        if self._search_job is not None:
            self.after_cancel(self._search_job)
        self._search_job = self.after(150, self._refresh_list)

    def _refresh_list(self):
        if self._search_job is not None:
            self.after_cancel(self._search_job)
            self._search_job = None
        for child in self._timeline_list.winfo_children():
            child.destroy()
        self._selection_boxes.clear()
        if not self._timeline:
            self._list_label("还没有课程证据", 0)
            return
        query = self._query.get().strip()
        if query:
            hits = search_evidence(self._timeline, query, limit=8)
            self._search_info.configure(text=f"{len(hits)} 条结果")
            if not hits:
                self._list_label("没有匹配的字幕或画面文字", 0)
            for row, hit in enumerate(hits):
                self._evidence_row(row, hit["start"], hit["text"], hit.get("frame_id"), use_frame_time=False)
        else:
            self._search_info.configure(text=f"{len(self._frames)} 张候选")
            self._show_chapters()
        self._sync_controls()

    def _list_label(self, text, row, image=None):
        label = self._label(self._timeline_list, text, tone=T.TEXT_MUTED, font=T.mono(11))
        if image:
            label.configure(image=image, compound="left", text=f"  {text}")
        label.grid(row=row, column=0, sticky="ew", padx=6, pady=(4, 2))

    def _thumbnail(self, frame_id):
        if frame_id not in self._frames:
            return None
        if frame_id not in self._thumbnail_images:
            try:
                with Image.open(self.output_dir / self._frames[frame_id]["path"]) as image:
                    image.draft("RGB", (96, 54))
                    thumb = image.convert("RGB")
                thumb.thumbnail((64, 36), Image.Resampling.LANCZOS)
                self._thumbnail_images[frame_id] = ctk.CTkImage(thumb, size=thumb.size)
            except (OSError, ValueError):
                self._thumbnail_images[frame_id] = None
        return self._thumbnail_images[frame_id]

    def _show_chapters(self):
        if not self._frames:
            self._list_label("没有可附加的截图。可用字幕生成笔记。", 0)
            return
        row = 0
        visited = set()
        frames = iter(self._frames.values())
        frame = next(frames, None)
        for chapter in self._timeline.get("chapters", []):
            start, end = chapter["start"], chapter["end"]
            representative = chapter.get("frame_id")
            self._list_label(f"{_timestamp(start, precise=False)}–{_timestamp(end, precise=False)}",
                             row, self._thumbnail(representative))
            row += 1
            while frame is not None and frame["time"] < end:
                if frame["time"] >= start:
                    self._frame_row(row, frame)
                    visited.add(frame["id"])
                    row += 1
                frame = next(frames, None)
        for frame in self._frames.values():
            if frame["id"] not in visited:
                self._frame_row(row, frame)
                row += 1

    def _frame_row(self, row, frame):
        text = frame.get("ocr") or ("需核对图文" if frame.get("match") == "weak" else "候选画面")
        self._evidence_row(row, frame["time"], text, frame["id"], use_frame_time=True)

    def _evidence_row(self, row, seconds, text, frame_id, *, use_frame_time):
        holder = ctk.CTkFrame(self._timeline_list, fg_color="transparent")
        holder.grid(row=row, column=0, sticky="ew", padx=3, pady=1)
        holder.grid_columnconfigure(1, weight=1)
        if frame_id in self._frames:
            checkbox = ctk.CTkCheckBox(holder, text="", width=21, checkbox_width=16,
                                       checkbox_height=16, fg_color=T.PRIMARY,
                                       border_color=T.BORDER_HOV, hover_color=T.BG_CARD,
                                       command=lambda: self._set_selected(frame_id, frame_id not in self._selected))
            if frame_id in self._selected:
                checkbox.select()
            checkbox.grid(row=0, column=0, padx=(4, 2))
            self._selection_boxes.setdefault(frame_id, []).append(checkbox)
        snippet = " ".join(text.split())
        if len(snippet) > 26:
            snippet = snippet[:25] + "…"
        button = ctk.CTkButton(holder, text=f"{_timestamp(seconds)}  {snippet}", height=32,
                               font=self._font(12), anchor="w", corner_radius=T.RADIUS_BTN,
                               fg_color="transparent", hover_color=T.BG_SUBTLE, text_color=T.TEXT,
                               command=lambda: self._seek_frame(frame_id) if use_frame_time else self.seek(seconds))
        button.grid(row=0, column=1, sticky="ew", padx=(2, 4))

    def _set_selected(self, frame_id, selected):
        if selected:
            self._selected[frame_id] = self._crop_paths.get(frame_id)
        else:
            self._selected.pop(frame_id, None)
        for checkbox in self._selection_boxes.get(frame_id, []):
            (checkbox.select if selected else checkbox.deselect)()
        self._sync_controls()

    def _toggle_active(self):
        if not self._busy and self._preview_frame:
            frame_id = self._preview_frame["id"]
            self._set_selected(frame_id, frame_id not in self._selected)

    def _replace_crop(self):
        if self._busy or not self._preview_frame:
            return
        frame_id = self._preview_frame["id"]
        if frame_id in self._crop_paths:
            del self._crop_paths[frame_id]
            self._set_selected(frame_id, frame_id in self._selected)
            self._seek_frame(frame_id)
            return
        chosen = filedialog.askopenfilename(parent=self, title="选择此时刻的裁图",
                                             filetypes=[("图像", "*.png *.jpg *.jpeg *.webp")])
        if not chosen:
            return
        try:
            with Image.open(chosen) as image:
                image.verify()
        except (OSError, ValueError):
            self.set_error("无法读取这张裁图，请选择可打开的图像。")
            return
        self._crop_paths[frame_id] = str(Path(chosen).resolve())
        self._set_selected(frame_id, True)
        self._seek_frame(frame_id)

    def _seek_frame(self, frame_id):
        frame = self._frames.get(frame_id)
        if frame is None:
            return
        path = self._crop_paths.get(frame_id) or (self.output_dir / frame["path"])
        self._start_preview(frame["time"], frame, path)

    def seek(self, seconds):
        """Show the actual displayed frame for a timestamp from any course surface."""
        seconds = max(0.0, float(seconds))
        for frame in self._frames.values():
            if abs(frame["time"] - seconds) < 0.001:
                self._seek_frame(frame["id"])
                return
        self._start_preview(seconds)

    def _start_preview(self, seconds, frame=None, candidate_path=None):
        self._tabs.set("证据")
        self._preview_frame = frame
        self._preview_seconds = seconds
        self._raw_image = None
        self._display_image = None
        # An empty Tk image name clears the previous image during an async seek.
        self._image_label.configure(image="", text="正在读取画面…")
        self._time_label.configure(text=_timestamp(seconds))
        self._update_context(seconds)
        self._sync_controls()
        if self._preview_future is not None:
            self._preview_future.cancel()
        cropped = frame is not None and frame["id"] in self._crop_paths
        self._preview_future = self._executor.submit(_read_preview, self.video_path, seconds,
                                                      candidate_path, cropped=cropped)
        if self._preview_poll is None:
            self._preview_poll = self.after(30, self._poll_preview)

    def _poll_preview(self):
        self._preview_poll = None
        future = self._preview_future
        if future is None:
            return
        if not future.done():
            self._preview_poll = self.after(30, self._poll_preview)
            return
        self._preview_future = None
        try:
            preview = future.result()
        except Exception:
            preview = None
        if preview is None:
            cropped = self._preview_frame and self._preview_frame["id"] in self._crop_paths
            self._image_label.configure(text="无法读取裁图，可恢复原图" if cropped else "无法读取此时刻的画面")
            self._sync_controls()
            return
        actual, self._raw_image = preview
        stamp = _timestamp(actual)
        if abs(actual - self._preview_seconds) >= 0.001:
            stamp += f"  ·  定位 {_timestamp(self._preview_seconds)}"
        if self._preview_frame and self._preview_frame["id"] in self._crop_paths:
            stamp += "  ·  裁图"
        self._time_label.configure(text=stamp)
        self._update_context(actual)
        self._refresh_image()
        self._sync_controls()

    def _refresh_image(self):
        if self._raw_image is None:
            return
        width, height = self._raw_image.size
        scale = self._image_label._get_widget_scaling()
        avail_width = max(1, self._image_host.winfo_width() / scale - 6)
        avail_height = max(1, self._image_host.winfo_height() / scale - 6)
        ratio = min(avail_width / width, avail_height / height, 1.0)
        fit = (max(1, int(width * ratio)), max(1, int(height * ratio)))
        if self._display_image is None:
            self._display_image = ctk.CTkImage(self._raw_image, size=fit)
            self._image_label.configure(image=self._display_image, text="")
        elif self._display_image.cget("size") != fit:
            self._display_image.configure(size=fit)

    def _update_context(self, actual):
        active = [item for item in self._segments if item["start"] <= actual < item["end"]]
        frame = self._preview_frame
        if frame is None:
            frame = next((item for item in self._frames.values()
                          if item["start"] <= actual < item["end"]), None)
        if not active and frame:
            linked = set(frame.get("segment_ids", ()))
            active = [item for item in self._segments if item["id"] in linked]
        snippets = [f"[{_timestamp(item['start'])}] {item['text']}" for item in active[:4]]
        content = ["关联字幕", *snippets] if snippets else ["此时刻没有关联字幕"]
        if frame and frame.get("match") == "weak":
            content.append("图文关联较弱，可从左侧核对相邻画面。")
        if frame and frame.get("ocr") and frame["id"] not in self._crop_paths:
            content.extend(("", "画面文字", frame["ocr"][:700]))
        self._context.configure(state="normal")
        self._context.delete("1.0", "end")
        self._context.insert("1.0", "\n".join(content))
        self._bind_time_links(self._context)
        self._context.configure(state="disabled")

    def _bind_time_links(self, textbox):
        text = textbox._textbox
        for tag in text.tag_names():
            if tag.startswith("course-time-"):
                text.tag_delete(tag)
        cursor = "1.0"
        for index, match in enumerate(_TIME_LINK.finditer(text.get("1.0", "end-1c"))):
            token = match.group(0)
            start = text.search(token, cursor, stopindex="end", exact=True)
            if not start:
                break
            cursor = text.index(f"{start}+{len(token)}c")
            tag = f"course-time-{index}"
            text.tag_configure(tag, underline=True, font=(T._pick_mono_family(), 11))
            text.tag_add(tag, start, cursor)
            text.tag_bind(tag, "<Button-1>", lambda _ev, at=_seconds(match.group(1)): self.seek(at))
            text.tag_bind(tag, "<Enter>", lambda _ev: text.configure(cursor="hand2"))
            text.tag_bind(tag, "<Leave>", lambda _ev: text.configure(cursor=""))

    def set_result(self, result, *, action="generate", selection=None, restore_choices=False):
        previous = self._result
        self._result = result
        if action == "generate":
            self._result_selection = selection
        if restore_choices and self._project_root is not None:
            self._refresh_styles(result.get("style_id"))
            if result.get("diagram_type") in self._diagram_choices:
                self._diagram_name.set(self._diagram_choices[result["diagram_type"]])
            if result.get("layout") in self._layout_choices:
                self._layout_name.set(self._layout_choices[result["layout"]])
        for field, title in _RESULT_TABS.items():
            if field in self._result_boxes and previous is not None and previous[field] == result[field]:
                continue
            if field not in self._result_boxes:
                tab = self._tabs.add(title)
                tab.grid_rowconfigure(0, weight=1)
                tab.grid_columnconfigure(0, weight=1)
                box = ctk.CTkTextbox(tab, fg_color=T.BG, text_color=T.TEXT, wrap="char",
                                     font=self._font(12), scrollbar_button_color=T.BORDER,
                                     scrollbar_button_hover_color=T.BORDER_HOV)
                box.grid(row=0, column=0, sticky="nsew")
                self._result_boxes[field] = box
            box = self._result_boxes[field]
            # Exported Markdown keeps the image links. In the native workspace the
            # timestamp opens the corresponding image in the evidence pane.
            mdview.render_markdown(box, _SCREENSHOT_LINK.sub("", result[field]))
            self._bind_time_links(box)
        status = {"generate": "课程笔记已生成", "redraw": "导图已更新",
                  "restyle": "课程笔记已重新排版"}[action]
        if restore_choices:
            status = "已打开上次课程结果"
        if result.get("diagram_status") == "insufficient" and result.get("diagram_reason"):
            status += f"。{result['diagram_reason']}"
        if action == "generate":
            self._tabs.set("笔记")
        self._stage_label.configure(text=status, text_color=T.OK)
        self._sync_controls()

    def _sync_controls(self):
        enabled = "disabled" if self._busy else "normal"
        for checkboxes in self._selection_boxes.values():
            for checkbox in checkboxes:
                checkbox.configure(state=enabled)
        self._import_button.configure(state=enabled)
        if self._srt_path:
            self._clear_srt_button.grid()
            self._clear_srt_button.configure(state=enabled)
        else:
            self._clear_srt_button.grid_remove()
        if self._timeline and not self._subtitle_dirty:
            self._prepare_again_button.grid()
            self._prepare_again_button.configure(state=enabled)
        else:
            self._prepare_again_button.grid_remove()
        self._search.configure(state="normal" if self._timeline else "disabled")
        ready = self._timeline and not self._subtitle_dirty
        style_id = self._style_labels.get(self._style_name.get()) if self._project_root is not None else None
        can_generate = self._project_root is None or style_id is not None
        action = self._result_update(style_id) if ready and style_id else None
        labels = {"redraw": "更新导图", "restyle": "重新排版"}
        self._main_button.configure(text=labels.get(action, "生成笔记") if ready else "准备证据",
                                    state=enabled if not ready or can_generate else "disabled")
        self._model_entry.configure(state=enabled if ready or self._on_style_draft else "disabled")
        if self._project_root is not None:
            self._diagram_select.configure(state=enabled)
            self._style_select.configure(state=enabled if self._style_labels else "disabled")
            self._layout_select.configure(state=enabled)
            self._manage_styles.configure(state=enabled if self._on_style_draft else "disabled")
        self._toggle_frame.configure(state=enabled if self._preview_frame else "disabled",
                                     text="取消选帧" if self._preview_frame and
                                     self._preview_frame["id"] in self._selected else "选用此帧")
        self._crop_button.configure(state=enabled if self._preview_frame else "disabled",
                                    text="还原原图" if self._preview_frame and
                                    self._preview_frame["id"] in self._crop_paths else "替换裁图")
        self._zoom_button.configure(state="normal" if self._raw_image is not None else "disabled")
        if self._busy:
            self._cancel_button.grid()
        else:
            self._cancel_button.grid_remove()
        self._set_export_controls(enabled)
        footer = []
        if self._timeline:
            footer = [f"已选 {len(self._selected)} 张",
                      _OCR_STATUS.get(self._timeline.get("ocr_status"), "OCR 状态未知")]
        if self._result:
            if self._project_root is not None and self._result.get("style_title"):
                layout = self._result.get("resolved_layout") or self._result.get("layout")
                choices = [self._result["style_title"]]
                if diagram_name := self._diagram_choices.get(self._result.get("diagram_type")):
                    choices.append(diagram_name)
                if layout_name := self._layout_choices.get(layout):
                    choices.append(layout_name)
                footer.append("结果 " + " / ".join(choices))
            usage = self._result.get("usage") or {}
            input_tokens = usage.get("input_tokens")
            output_tokens = usage.get("output_tokens")
            stats = f"输入 {input_tokens:,} / 输出 {output_tokens:,} Token" if (
                input_tokens is not None and output_tokens is not None) else "Token 用量未返回"
            footer.append(f"本次附图 {self._result.get('image_count', 0)} 张 · {stats}")
        self._footer_info.configure(text="   ·   ".join(footer))

    def _set_export_controls(self, state):
        buttons = [(self._open_button, self._timeline), (self._save_button, self._result)]
        if self._project_root is not None:
            result_buttons = self._result_action_buttons()
            if result_buttons:
                self._result_actions.grid()
            else:
                self._result_actions.grid_remove()
            buttons.extend((button, button in result_buttons) for button in
                           (self._open_html, self._open_svg, self._redraw, self._re_layout))
        for button, visible in buttons:
            if visible:
                button.grid()
                button.configure(state=state)
            else:
                button.grid_remove()
        if self._project_root is not None and self._can_redraw() and self._diagram_id() == self._result.get("diagram_type"):
            self._redraw.configure(state="disabled")

    def _result_action_buttons(self):
        paths = (self._result or {}).get("paths", {})
        return [button for button, visible in
                ((self._open_html, paths.get("html")), (self._open_svg, paths.get("svg")),
                 (self._redraw, self._can_redraw()),
                 (self._re_layout, paths.get("snapshot") and self._on_restyle)) if visible]

    def _open_output(self):
        paths = (self._result or {}).get("paths", {})
        artifact = paths.get("html") or paths.get("notes")
        folder = Path(artifact).parent if artifact else self.output_dir
        try:
            if os.name == "nt":
                os.startfile(folder)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
        except OSError as exc:
            self.set_error(f"无法打开产物目录：{exc}")

    def _open_artifact(self, key):
        path = (self._result or {}).get("paths", {}).get(key)
        if not path:
            return
        try:
            open_in_browser(path)
        except OSError as exc:
            self.set_error(f"打开生成文件失败。{exc}")

    def _save_csv(self):
        source = self._result.get("paths", {}).get("csv") if self._result else None
        if not source:
            self.set_error("此结果没有可导出的 CSV。")
            return
        target = filedialog.asksaveasfilename(parent=self, title="导出复习卡 CSV",
                                              defaultextension=".csv", initialfile=Path(source).name,
                                              filetypes=[("CSV 文件", "*.csv")])
        if not target:
            return
        try:
            if Path(source).resolve() != Path(target).resolve():
                shutil.copyfile(source, target)
            self._stage_label.configure(text="复习卡已导出", text_color=T.OK)
        except OSError as exc:
            self.set_error(f"无法导出复习卡：{exc}")

    def _show_large(self):
        if self._raw_image is None:
            return
        if self._zoom_window is not None and self._zoom_window.winfo_exists():
            self._zoom_window.destroy()
        image = self._raw_image
        popup = ctk.CTkToplevel(self)
        self._zoom_window = popup
        popup.title(f"画面 · {self._time_label.cget('text')}")
        popup.geometry("840x600")
        popup.configure(fg_color=T.BG)
        popup.transient(self)
        popup.grid_columnconfigure(0, weight=1)
        popup.grid_rowconfigure(0, weight=1)
        canvas = tk.Canvas(popup, bg=T.BG, highlightthickness=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        horizontal = ctk.CTkScrollbar(popup, orientation="horizontal", command=canvas.xview)
        vertical = ctk.CTkScrollbar(popup, command=canvas.yview)
        horizontal.grid(row=1, column=0, sticky="ew")
        vertical.grid(row=0, column=1, sticky="ns")
        canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        controls = ctk.CTkFrame(popup, fg_color="transparent")
        controls.grid(row=2, column=0, sticky="e", padx=T.PAD, pady=6)
        display = {"fit": True, "image": None}

        def draw(*_args):
            if display["fit"]:
                fitted = image.copy()
                fitted.thumbnail((max(1, canvas.winfo_width()), max(1, canvas.winfo_height())),
                                 Image.Resampling.LANCZOS)
            else:
                fitted = image
            display["image"] = ImageTk.PhotoImage(fitted, master=canvas)
            canvas.delete("all")
            canvas.create_image(0, 0, image=display["image"], anchor="nw")
            canvas.configure(scrollregion=(0, 0, fitted.width, fitted.height))

        def set_fit(fit):
            display["fit"] = fit
            draw()

        ghost_button(controls, "适合窗口", lambda: set_fit(True), height=30,
                     font=self._font(12)).pack(side="left", padx=(0, 6))
        primary_button(controls, "实际尺寸", lambda: set_fit(False), height=30,
                       font=self._font(12)).pack(side="left")
        canvas.bind("<Configure>", draw)

    def destroy(self):
        self._closing = True
        for job in (self._preview_poll, self._resize_job, self._resize_image_job, self._search_job):
            if job is not None:
                self.after_cancel(job)
        self._query.trace_remove("write", self._query_trace)
        self._executor.shutdown(wait=False, cancel_futures=True)
        super().destroy()
