"""Native notes workspace. The app owns job and source lifetimes."""

from bisect import bisect_right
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

from core.ai_selection import AISelection
from core.course.timeline import search_evidence
from core.media_meta import frame_at_with_time
from . import mdview, theme as T
from .course_styles import CourseStyleDialog, open_in_browser, style_labels, style_menu
from .overflow import OverflowText
from .scrolling import ScrollViewport, wheel_units
from .selection import select_rows, selection_modifiers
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
    def __init__(self, parent, source_title, output_dir, *,
                 on_prepare, on_generate, on_cancel, on_close, project_root=None,
                 on_style_draft=None, on_restyle=None, on_redraw=None, ai_selection=None):
        super().__init__(parent)
        self.title("AI 笔记生成器")
        self.geometry("960x660")
        self.minsize(620, 540)
        self.configure(fg_color=T.BG)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", on_close)

        self.video_path = None
        self._source_title = str(source_title)
        self.output_dir = Path(output_dir)
        self._on_prepare = on_prepare
        self._on_generate = on_generate
        self._on_cancel = on_cancel
        self._project_root = project_root
        self._on_style_draft = on_style_draft
        self._on_restyle = on_restyle
        self._on_redraw = on_redraw
        self._ai_selection = ai_selection or AISelection(
            engine="codex", model=None, supports_images=None,
        )
        self._style_dialog = None
        self._style_labels = {}
        self._style_revisions = {}
        self._style_compact = None
        self._timeline = None
        self._frames = {}
        self._segments = []
        self._segment_starts = []
        self._text_cue_rows = {}
        self._selected = {}
        self._crop_paths = {}
        self._selection_boxes = {}
        self._frame_rows = {}
        self._highlighted_frames = set()
        self._frame_anchor = None
        self._result = None
        self._result_selection = None
        self._result_boxes = {}
        self._busy = False
        self._cancelling = False
        self._stage = "等待准备"
        self._progress_fraction = None
        self._evidence_count = ""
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
        self._evidence_layout = None
        self._zoom_window = None
        self._build()
        if self._project_root is not None:
            self._refresh_styles()
        self.bind("<Configure>", self._schedule_layout)
        self._sync_controls()

    def _label(self, parent, text="", *, tone=T.TEXT, font=None, **kw):
        return ctk.CTkLabel(parent, text=text, font=font or T.font(12),
                            text_color=tone, anchor="w", justify="left", **kw)

    def _set_stage(self, text, tone=T.TEXT_MUTED):
        self._stage = text
        self._footer_info.configure(text_color=tone)
        self._update_footer_status()

    def set_ai_selection(self, selection):
        self._ai_selection = selection
        self._ai_text.set(f"AI · {selection.label}")

    def _entry(self, parent, *, placeholder, variable, width=140):
        return ctk.CTkEntry(parent, placeholder_text=placeholder, textvariable=variable,
                            font=T.font(12), width=width, height=32, fg_color=T.BG,
                            border_color=T.BORDER, border_width=1,
                            corner_radius=T.RADIUS_BTN, text_color=T.TEXT,
                            placeholder_text_color=T.TEXT_MUTED)

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=T.PAD, pady=(T.PAD, T.GAP))
        header.grid_columnconfigure(0, weight=1)
        self._source_label = self._label(header, font=T.font(16, "bold"), width=1)
        self._source_label.grid(row=0, column=0, sticky="ew")
        self._source_text = OverflowText(self._source_label)
        self._source_text.set(self._source_title)

        self._tabs = _CourseTabs(
            self, fg_color=T.BG, border_width=2, border_color=T.BORDER,
            corner_radius=T.RADIUS, segmented_button_fg_color=T.BG_SUBTLE,
            segmented_button_selected_color=T.BG, segmented_button_selected_hover_color=T.BG,
            segmented_button_unselected_color=T.BG_SUBTLE,
            segmented_button_unselected_hover_color=T.BG_CARD, text_color=T.TEXT,
            segmented_button_font=T.font(12),
        )
        self._tabs.grid(row=1, column=0, sticky="nsew", padx=T.PAD)
        evidence = self._tabs.add("证据")
        self._build_evidence(evidence)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        self._footer = footer
        footer.grid(row=2, column=0, sticky="ew", padx=T.PAD, pady=(T.GAP, T.PAD))
        footer.grid_columnconfigure(0, weight=1)
        status = ctk.CTkFrame(footer, fg_color="transparent", width=1)
        status.grid(row=3 if self._project_root is not None else 1, column=0,
                    sticky="ew", padx=(0, T.GAP))
        status.grid_columnconfigure(0, weight=1)
        self._footer_info = self._label(status, tone=T.TEXT_MUTED, height=18, width=1)
        self._footer_info.grid(row=0, column=0, sticky="ew")
        self._footer_text = OverflowText(self._footer_info)
        self._progress = ctk.CTkProgressBar(status, width=1, height=2, corner_radius=0,
                                           progress_color=T.OK, fg_color=T.BORDER)
        self._progress.set(0)
        self._ai_label = self._label(footer, tone=T.TEXT_MUTED, height=20, width=1)
        self._ai_text = OverflowText(self._ai_label)
        self.set_ai_selection(self._ai_selection)
        if self._project_root is not None:
            self._build_style_controls(footer)
            footer.bind("<Configure>", self._schedule_layout)
        else:
            self._ai_label.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        actions = ctk.CTkFrame(footer, fg_color="transparent")
        actions.grid(row=3 if self._project_root is not None else 1, column=1, sticky="e")
        if self._project_root is not None:
            self._result_actions = ctk.CTkFrame(footer, fg_color="transparent")
            self._result_actions.grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 6))
            self._build_style_results(self._result_actions)
        self._open_button = ghost_button(actions, "打开目录", self._open_output, height=34, width=72)
        self._open_button.grid(row=0, column=0, padx=(0, 6))
        self._save_button = ghost_button(actions, "导出 CSV", self._save_csv, height=34, width=76)
        self._save_button.grid(row=0, column=1, padx=(0, 6))
        self._cancel_button = danger_button(actions, "取消", self._on_cancel, height=34, width=58)
        self._cancel_button.grid(row=0, column=2, padx=(0, 6))
        self._main_button = primary_button(actions, "准备证据", self._run_action, height=34, width=92)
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
        self._label(style_bar, "思维结构", tone=T.TEXT_MUTED).grid(
            row=0, column=0, padx=(0, 4))
        self._diagram_select = style_menu(style_bar, DIAGRAM_TYPES.values(), self._diagram_name,
                                          width=82, command=self._settings_changed)
        self._diagram_select.grid(row=0, column=1, padx=(0, 8))
        self._label(style_bar, "体裁风格", tone=T.TEXT_MUTED).grid(
            row=0, column=2, padx=(0, 4))
        self._style_name = tk.StringVar(master=self)
        self._style_select = style_menu(style_bar, [], self._style_name,
                                         width=110, command=self._settings_changed)
        self._style_select.grid(row=0, column=3, padx=(0, 8))
        self._label(style_bar, "视觉版式", tone=T.TEXT_MUTED).grid(
            row=0, column=4, padx=(0, 4))
        self._layout_choices = LAYOUT_CHOICES
        self._layout_name = tk.StringVar(master=self, value=LAYOUT_CHOICES["reading"])
        self._layout_select = style_menu(style_bar, LAYOUT_CHOICES.values(), self._layout_name,
                                         width=96, command=self._settings_changed)
        self._layout_select.grid(row=0, column=5, padx=(0, 8))
        self._manage_styles = ghost_button(style_bar, "管理 Skill", self._show_style_dialog, height=32, width=82)
        self._manage_styles.grid(row=0, column=6)

    def _build_style_results(self, actions):
        self._open_html = ghost_button(actions, "打开 HTML", lambda: self._open_artifact("html"),
                                       height=34, width=82)
        self._open_svg = ghost_button(actions, "打开导图", lambda: self._open_artifact("svg"),
                                      height=34, width=76)
        self._redraw = ghost_button(actions, "更新导图", self._run_redraw, height=34, width=76)
        self._re_layout = ghost_button(actions, "重新排版", self._run_relayout, height=34, width=76)
        self._open_html.grid(row=0, column=0, padx=(0, 6))
        self._open_svg.grid(row=0, column=1, padx=(0, 6))
        self._redraw.grid(row=0, column=2, padx=(0, 6))
        self._re_layout.grid(row=0, column=3)

    def _layout_style_actions(self, width):
        scale = self._style_bar._get_widget_scaling()
        style_width = self._style_bar.winfo_reqwidth() / scale
        # The action column can contain all four buttons during a job.
        compact = width < max(825, style_width + 320 + 2 * T.PAD + T.GAP)
        if compact == self._style_compact:
            return
        self._style_compact = compact
        self._style_bar.grid(row=0, column=0, columnspan=2 if compact else 1,
                             sticky="w", pady=(0, 6))
        self._ai_label.grid(row=1 if compact else 0, column=0 if compact else 1,
                            columnspan=2 if compact else 1, sticky="ew",
                            padx=0 if compact else (T.GAP, 0), pady=(0, 6))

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
            self._set_stage(f"读取体裁风格失败。{exc}", T.ERR)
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
            self, self._project_root, self._style_labels.get(self._style_name.get()),
            on_draft=self._request_style_draft, on_cancel=self._on_cancel, on_saved=self._refresh_styles,
        )

    def _request_style_draft(self, request, mode, base_id):
        self._on_style_draft(request, mode, base_id, self._ai_selection)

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
                and self._timeline
                and self._result.get("course_id") == self._timeline["course_id"]
                and self._result.get("timeline_cache_key") in (None, self._timeline.get("cache_key")))

    def _can_redraw(self):
        return self._on_redraw is not None and self._has_current_units()

    def _run_redraw(self):
        if not self._busy and self._can_redraw() and self._diagram_id() != self._result.get("diagram_type"):
            self._on_redraw(self._result, self._diagram_id(), self._ai_selection,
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
        self._search_label = self._label(search_row, "搜索文字", tone=T.TEXT_MUTED)
        self._search_label.grid(row=0, column=0, padx=(0, 8))
        self._query = tk.StringVar(master=self)
        self._search = self._entry(search_row, placeholder="搜索转录或字幕", variable=self._query)
        self._search.grid(row=0, column=1, sticky="ew")
        self._search.bind("<Return>", lambda _event: self._refresh_list())
        self._query_trace = self._query.trace_add("write", self._schedule_search)
        self._toggle_all_button = ghost_button(search_row, "全选截图", self._toggle_all_frames,
                                               height=32, width=74)
        self._prepare_again_button = ghost_button(search_row, "重新准备", self._prepare_again,
                                                  height=32, width=78)
        self._prepare_again_button.grid(row=0, column=3, padx=(8, 0))

        self._evidence_body = ctk.CTkFrame(evidence, fg_color="transparent")
        self._evidence_body.grid(row=1, column=0, sticky="nsew")
        self._text_evidence = ctk.CTkTextbox(self._evidence_body, fg_color=T.BG, text_color=T.TEXT,
                                             font=T.font(12), wrap="char", border_width=1,
                                             border_color=T.BORDER, activate_scrollbars=False)
        self._text_evidence.configure(state="disabled")
        self._timeline_host = ctk.CTkFrame(self._evidence_body, width=278, height=102,
                                           fg_color="transparent")
        self._timeline_host.grid_propagate(False)
        self._timeline_host.grid_columnconfigure(0, weight=1)
        self._timeline_host.grid_rowconfigure(0, weight=1)
        self._timeline_view = ScrollViewport(
            self._timeline_host, width=250, height=78, fg_color=T.BG,
            border_width=2, border_color=T.BORDER, corner_radius=T.RADIUS,
        )
        self._timeline_view.grid(row=0, column=0, sticky="nsew")
        self._timeline_list = self._timeline_view.content
        self._timeline_list.grid_columnconfigure(0, weight=1)

        self._preview = ctk.CTkFrame(self._evidence_body, fg_color=T.BG, corner_radius=T.RADIUS,
                                     border_width=2, border_color=T.BORDER)
        self._preview.grid_columnconfigure((0, 1), weight=1, uniform="preview")
        self._preview.grid_rowconfigure(1, weight=1)
        self._image_host = ctk.CTkFrame(self._preview, width=1, height=52,
                                        fg_color=T.BG_SUBTLE, corner_radius=T.RADIUS)
        self._image_host.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(8, 4), pady=(8, 4))
        self._image_host.bind("<Configure>", self._schedule_image_resize)
        self._image_label = ctk.CTkLabel(self._image_host, text="准备证据后可查看画面",
                                         font=T.font(12), text_color=T.TEXT_MUTED,
                                         fg_color=T.BG_SUBTLE, corner_radius=T.RADIUS)
        self._image_label.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._image_label.bind("<Button-1>", lambda _event: self._show_large())
        self._time_label = self._label(self._preview, font=T.mono(11), tone=T.TEXT_MUTED, height=20, width=1)
        self._time_label.grid(row=0, column=1, sticky="ew", padx=(8, 10), pady=(8, 0))
        self._time_text = OverflowText(self._time_label)
        preview_actions = ctk.CTkFrame(self._preview, fg_color="transparent")
        preview_actions.grid(row=2, column=0, columnspan=2, sticky="w", padx=10, pady=(4, 8))
        self._toggle_frame = ghost_button(preview_actions, "选用此帧", self._toggle_active, height=30, width=76)
        self._toggle_frame.grid(row=0, column=0, padx=(0, 6))
        self._crop_button = ghost_button(preview_actions, "替换裁图", self._replace_crop, height=30, width=76)
        self._crop_button.grid(row=0, column=1, padx=(0, 6))
        self._zoom_button = ghost_button(preview_actions, "放大查看", self._show_large, height=30, width=76)
        self._zoom_button.grid(row=0, column=2)
        self._context = ctk.CTkTextbox(self._preview, fg_color=T.BG, text_color=T.TEXT,
                                       font=T.font(12), wrap="char", width=1, height=48,
                                       border_width=0, activate_scrollbars=False)
        self._context.grid(row=1, column=1, sticky="nsew", padx=(4, 8), pady=(0, 4))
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
        layout = "text" if self.video_path is None else "stacked" if narrow else "side"
        if layout == self._evidence_layout:
            return
        self._evidence_layout = layout
        body = self._evidence_body
        if layout == "text":
            body.grid_columnconfigure(0, weight=1)
            body.grid_columnconfigure(1, weight=0)
            body.grid_rowconfigure(0, weight=1)
            body.grid_rowconfigure(1, weight=0)
            self._timeline_host.grid_remove()
            self._preview.grid_remove()
            self._text_evidence.grid(row=0, column=0, sticky="nsew")
            return
        self._text_evidence.grid_remove()
        body.grid_columnconfigure(0, weight=1 if narrow else 0)
        body.grid_columnconfigure(1, weight=0 if narrow else 1)
        body.grid_rowconfigure(0, weight=0 if narrow else 1)
        body.grid_rowconfigure(1, weight=1 if narrow else 0)
        self._timeline_host.configure(height=72 if narrow else 102)
        if narrow:
            self._timeline_host.grid(row=0, column=0, sticky="ew", padx=0, pady=(0, T.GAP))
            self._preview.grid(row=1, column=0, sticky="nsew")
        else:
            self._timeline_host.grid(row=0, column=0, sticky="nsew", padx=(0, T.GAP), pady=0)
            self._preview.grid(row=0, column=1, sticky="nsew")

    def _run_action(self):
        if self._busy:
            return
        if not self._timeline:
            self._prepare_again()
        else:
            selected = dict(self._selected)
            ai_selection = self._ai_selection
            if self._project_root is None:
                if self._can_send_selected_images(selected):
                    self._on_generate(selected, ai_selection)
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
                    if options or self._can_send_selected_images(selected):
                        self._on_generate(selected, ai_selection, style_id, self._layout_id(),
                                          self._diagram_id(), **options)

    def _can_send_selected_images(self, selected):
        if selected and self._ai_selection.supports_images is False:
            self._set_stage("所选模型仅支持文字。请在主界面选择支持图片的模型，或清空选帧。", T.ERR)
            return False
        return True

    def _prepare_again(self):
        if not self._busy:
            self._on_prepare()

    def set_busy(self, busy, stage=None, fraction=None):
        self._busy = busy
        if not busy:
            self._cancelling = False
        self._progress_fraction = min(1.0, max(0.0, fraction)) if fraction is not None else None
        if self._style_dialog is not None and self._style_dialog.winfo_exists():
            self._style_dialog.set_busy(busy, stage)
        if stage is not None:
            self._set_stage(stage)
        if busy:
            self._progress.grid(row=1, column=0, sticky="ew", pady=(3, 0))
        else:
            self._progress.grid_forget()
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
                self._progress.set(self._progress_fraction)
        self._sync_controls()

    def set_cancelling(self):
        self._cancelling = True
        self.set_busy(True, "正在取消…", self._progress_fraction or 0)

    def set_error(self, message):
        self.set_busy(False, fraction=0)
        self._set_stage(str(message), T.ERR)

    def set_timeline(self, timeline, *, video_path=None, stage="证据已准备"):
        cache_key = timeline.get("cache_key")
        same_evidence = cache_key is not None and self._timeline is not None and (
            self._timeline.get("cache_key") == cache_key
        )
        previous_frame_id = (self._preview_frame or {}).get("id") if same_evidence else None
        if self._timeline is not None and not same_evidence:
            self._result = None
            self._result_selection = None
            self._tabs.set("证据")
            for field in self._result_boxes:
                self._tabs.delete(_RESULT_TABS[field])
            self._result_boxes.clear()
            if self._zoom_window is not None and self._zoom_window.winfo_exists():
                self._zoom_window.destroy()
            self._zoom_window = None
        self._timeline = timeline
        self.video_path = Path(video_path) if video_path is not None else None
        self._source_text.set(str(timeline.get("title") or self._source_title))
        has_video = self.video_path is not None
        self._frames = {frame["id"]: frame for frame in timeline["frames"]} if has_video else {}
        self._segments = timeline["segments"]
        self._segment_starts = [item["start"] for item in self._segments]
        if same_evidence:
            self._crop_paths = {name: path for name, path in self._crop_paths.items() if name in self._frames}
            self._selected = {name: self._crop_paths.get(name) for name in self._frames if name in self._selected}
        else:
            self._selected = dict.fromkeys(self._frames)
            self._crop_paths.clear()
            self._highlighted_frames.clear()
            self._frame_anchor = None
            self._query.set("")
        self._thumbnail_images.clear()
        self._preview_frame = None
        if self._preview_future is not None:
            self._preview_future.cancel()
            self._preview_future = None
        self._raw_image = None
        self._display_image = None
        self._search_label.configure(text="搜索字幕和 OCR" if has_video else "搜索文字")
        self._search.configure(placeholder_text="搜索字幕和画面文字" if has_video else "搜索转录或字幕")
        self._layout_evidence(self.winfo_width() / self._get_window_scaling())
        self._refresh_list()
        self._tabs.set("证据")
        self._set_stage(stage, T.OK)
        if has_video and self._frames:
            frame_id = previous_frame_id if previous_frame_id in self._frames else next(iter(self._frames))
            self._seek_frame(frame_id)
        elif has_video:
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
        self._timeline_view.scroll_to_top()
        self._selection_boxes.clear()
        self._frame_rows.clear()
        if not self._timeline:
            self._evidence_count = ""
            self._render_text_evidence([], "准备后可查看证据")
            return
        query = self._query.get().strip()
        if self.video_path is None:
            self._refresh_text_evidence(query)
        elif query:
            hits = search_evidence(self._timeline, query, limit=8)
            self._evidence_count = f"{len(hits)} 条匹配"
            if not hits:
                self._list_label("没有匹配的字幕或画面文字", 0)
            for row, hit in enumerate(hits):
                self._evidence_row(row, hit["start"], hit["text"], hit.get("frame_id"), use_frame_time=False)
        else:
            self._evidence_count = f"{len(self._frames)} 张候选"
            self._show_chapters()
        self._highlighted_frames.intersection_update(self._frame_rows)
        if self._frame_anchor not in self._frame_rows:
            self._frame_anchor = None
        self._sync_controls()

    def _refresh_text_evidence(self, query):
        records = self._segments
        if query:
            records = search_evidence(self._timeline, query, limit=len(self._segments))
        self._evidence_count = f"{len(records)} 条匹配" if query else f"{len(records)} 段文字证据"
        message = "没有匹配的文字" if query else "没有可用的文字证据"
        self._render_text_evidence(records, message)

    def _render_text_evidence(self, records, empty_message):
        lines = []
        self._text_cue_rows.clear()
        line = 1
        for record in records:
            cue = f"[{_timestamp(record['start'])}] {record['text'].strip()}"
            last = line + cue.count("\n")
            self._text_cue_rows[record["id"]] = (f"{line}.0", f"{last}.end")
            lines.append(cue)
            line = last + 1
        box = self._text_evidence
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", "\n".join(lines) or empty_message)
        self._bind_time_links(box)
        box.yview_moveto(0)
        box.configure(state="disabled")

    def _seek_text(self, seconds):
        if not self._segments:
            return
        index = max(0, bisect_right(self._segment_starts, seconds) - 1)
        cue_id = self._segments[index]["id"]
        if cue_id not in self._text_cue_rows and self._query.get():
            self._query.set("")
            self._refresh_list()
        indices = self._text_cue_rows.get(cue_id)
        if indices is None:
            return
        text = self._text_evidence._textbox
        text.tag_configure("note-active-cue", background=T.HL_BG)
        text.tag_remove("note-active-cue", "1.0", "end")
        text.tag_add("note-active-cue", *indices)
        text.see(indices[0])

    def _list_label(self, text, row, image=None):
        label = self._label(self._timeline_list, text, tone=T.TEXT_MUTED, font=T.mono(11))
        if image:
            label.configure(image=image, compound="left", text=f"  {text}")
        label.grid(row=row, column=0, sticky="ew", padx=6, pady=(4, 2))
        self._timeline_view.bind_row(label)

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
        controls = ()
        if frame_id in self._frames:
            checkbox = ctk.CTkCheckBox(holder, text="", width=21, checkbox_width=16,
                                       checkbox_height=16, fg_color=T.PRIMARY,
                                       border_color=T.BORDER_HOV, hover_color=T.BG_CARD,
                                       command=lambda: self._toggle_attachment(frame_id))
            if frame_id in self._selected:
                checkbox.select()
            checkbox.grid(row=0, column=0, padx=(4, 2))
            self._selection_boxes.setdefault(frame_id, []).append(checkbox)
            controls = (checkbox,)
        button = ctk.CTkButton(holder, text="…", height=32, width=1,
                               font=T.font(12), anchor="w", corner_radius=T.RADIUS_BTN,
                               fg_color=T.BG_CARD if frame_id in self._highlighted_frames else "transparent",
                               hover_color=T.BG_SUBTLE, text_color=T.TEXT)
        button.grid(row=0, column=1, sticky="ew", padx=(2, 4))
        OverflowText(button, padding=14).set(f"{_timestamp(seconds)}  {' '.join(text.split())}")
        if frame_id in self._frames:
            self._frame_rows.setdefault(frame_id, []).append(button)
        self._timeline_view.bind_row(
            holder, lambda state: self._activate_evidence(frame_id, seconds, use_frame_time, state),
            exclude=controls, with_state=True,
        )

    def _activate_evidence(self, frame_id, seconds, use_frame_time, state):
        if frame_id in self._frame_rows:
            control, shift = selection_modifiers(state)
            previous = self._highlighted_frames
            self._highlighted_frames, self._frame_anchor = select_rows(
                self._frame_rows, previous, self._frame_anchor, frame_id, control=control, shift=shift,
            )
            for changed in previous ^ self._highlighted_frames:
                color = T.BG_CARD if changed in self._highlighted_frames else "transparent"
                for button in self._frame_rows.get(changed, ()):
                    button.configure(fg_color=color)
        if use_frame_time:
            self._seek_frame(frame_id)
        else:
            self.seek(seconds)

    def _toggle_attachment(self, frame_id):
        if self._busy:
            return
        ids = (frame_id,)
        if frame_id in self._highlighted_frames:
            ids = [item for item in self._frame_rows if item in self._highlighted_frames]
        self._set_selected(ids, frame_id not in self._selected)

    def _set_selected(self, frame_ids, selected):
        for frame_id in frame_ids:
            if selected:
                self._selected[frame_id] = self._crop_paths.get(frame_id)
            else:
                self._selected.pop(frame_id, None)
            for checkbox in self._selection_boxes.get(frame_id, ()):
                if bool(checkbox.get()) != selected:
                    (checkbox.select if selected else checkbox.deselect)()
        self._sync_controls()

    def _toggle_all_frames(self):
        if not self._busy and self._frames:
            self._set_selected(self._frames, len(self._selected) < len(self._frames))

    def _toggle_active(self):
        if not self._busy and self._preview_frame:
            frame_id = self._preview_frame["id"]
            self._set_selected((frame_id,), frame_id not in self._selected)

    def _replace_crop(self):
        if self._busy or not self._preview_frame:
            return
        frame_id = self._preview_frame["id"]
        if frame_id in self._crop_paths:
            del self._crop_paths[frame_id]
            self._set_selected((frame_id,), frame_id in self._selected)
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
        self._set_selected((frame_id,), True)
        self._seek_frame(frame_id)

    def _seek_frame(self, frame_id):
        frame = self._frames.get(frame_id)
        if frame is None:
            return
        path = self._crop_paths.get(frame_id) or (self.output_dir / frame["path"])
        self._start_preview(frame["time"], frame, path)

    def seek(self, seconds):
        """Open the evidence for a timestamp in the notes or the main window."""
        seconds = max(0.0, float(seconds))
        if self.video_path is None:
            self._tabs.set("证据")
            self._seek_text(seconds)
            return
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
        self._time_text.set(_timestamp(seconds))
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
        self._time_text.set(stamp)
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
            content.extend(("", "画面文字", frame["ocr"]))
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
        timestamp_font = textbox._apply_font_scaling(T.mono(11))
        for index, match in enumerate(_TIME_LINK.finditer(text.get("1.0", "end-1c"))):
            token = match.group(0)
            start = text.search(token, cursor, stopindex="end", exact=True)
            if not start:
                break
            cursor = text.index(f"{start}+{len(token)}c")
            tag = f"course-time-{index}"
            text.tag_configure(tag, underline=True, font=timestamp_font)
            text.tag_add(tag, start, cursor)
            # Tk can deliver a queued tag callback without event data after replacing the text.
            text.tag_bind(tag, "<Button-1>", lambda event=None, at=_seconds(match.group(1)):
                          self.seek(at) if event is not None else None)
            text.tag_bind(tag, "<Enter>", lambda event=None: text.configure(cursor="hand2") if event else None)
            text.tag_bind(tag, "<Leave>", lambda event=None: text.configure(cursor="") if event else None)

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
                                     font=T.font(12), activate_scrollbars=False)
                box.grid(row=0, column=0, sticky="nsew")
                self._result_boxes[field] = box
            box = self._result_boxes[field]
            # Exported Markdown keeps the image links. In the native workspace the
            # timestamp opens the corresponding image in the evidence pane.
            mdview.render_markdown(box, _SCREENSHOT_LINK.sub("", result[field]))
            self._bind_time_links(box)
        status = {"generate": "AI 笔记已生成", "redraw": "导图已更新",
                  "restyle": "笔记已重新排版"}[action]
        if restore_choices:
            status = "已打开上次笔记"
        if result.get("diagram_status") == "insufficient" and result.get("diagram_reason"):
            status += f"。{result['diagram_reason']}"
        if action == "generate" and not restore_choices:
            self._tabs.set("笔记")
        self._set_stage(status, T.OK)
        self._sync_controls()

    def _sync_controls(self):
        enabled = "disabled" if self._busy else "normal"
        for checkboxes in self._selection_boxes.values():
            for checkbox in checkboxes:
                if checkbox.cget("state") != enabled:
                    checkbox.configure(state=enabled)
        if self._frames:
            self._toggle_all_button.grid(row=0, column=2, padx=(8, 0))
            self._toggle_all_button.configure(
                state=enabled,
                text="清空选帧" if len(self._selected) == len(self._frames) else "全选截图",
            )
        else:
            self._toggle_all_button.grid_forget()
        if self._timeline:
            self._prepare_again_button.grid()
            self._prepare_again_button.configure(state=enabled)
        else:
            self._prepare_again_button.grid_remove()
        self._search.configure(state="normal" if self._timeline else "disabled")
        ready = self._timeline is not None
        style_id = self._style_labels.get(self._style_name.get()) if self._project_root is not None else None
        can_generate = self._project_root is None or style_id is not None
        action = self._result_update(style_id) if ready and style_id else None
        labels = {"redraw": "更新导图", "restyle": "重新排版"}
        self._main_button.configure(text=labels.get(action, "生成笔记") if ready else "准备证据",
                                    state=enabled if not ready or can_generate else "disabled")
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
            self._cancel_button.grid(row=0, column=2, padx=(0, 6))
            self._cancel_button.configure(state="disabled" if self._cancelling else "normal")
        else:
            self._cancel_button.grid_forget()
        self._set_export_controls(enabled)
        self._update_footer_status()

    def _update_footer_status(self):
        stage = self._stage
        if self._busy and self._progress_fraction is not None:
            stage += f" {self._progress_fraction:.0%}"
        footer = [stage]
        if self._evidence_count:
            footer.append(self._evidence_count)
        if self._timeline and self.video_path is not None:
            footer.extend((f"已选 {len(self._selected)} 张截图",
                           _OCR_STATUS.get(self._timeline.get("ocr_status"), "OCR 状态未知")))
        if self._result:
            if self._project_root is not None and self._result.get("style_title"):
                layout = self._result.get("resolved_layout") or self._result.get("layout")
                choices = [self._result["style_title"]]
                if diagram_name := self._diagram_choices.get(self._result.get("diagram_type")):
                    choices.append(diagram_name)
                if layout_name := self._layout_choices.get(layout):
                    choices.append(layout_name)
                footer.append("结果 " + " / ".join(choices))
            result_ai = AISelection(engine=self._result.get("engine") or "codex",
                                    model=self._result.get("model") or self._result.get("model_requested"))
            footer.append(f"上次使用 {result_ai.label}")
            usage = self._result.get("usage") or {}
            input_tokens = usage.get("input_tokens")
            output_tokens = usage.get("output_tokens")
            stats = f"输入 {input_tokens:,} / 输出 {output_tokens:,} Token" if (
                input_tokens is not None and output_tokens is not None) else "Token 用量未返回"
            footer.append(f"本次附图 {self._result.get('image_count', 0)} 张 · {stats}"
                          if self.video_path is not None else stats)
        self._footer_text.set("   ·   ".join(footer))

    def _set_export_controls(self, state):
        buttons = [(self._open_button, self._timeline, 0, (0, 6)),
                   (self._save_button, self._result, 1, (0, 6))]
        if self._project_root is not None:
            result_buttons = self._result_action_buttons()
            if result_buttons:
                self._result_actions.grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 6))
            else:
                self._result_actions.grid_forget()
            buttons.extend((button, button in result_buttons, column, (0, 6) if column < 3 else 0)
                           for column, button in enumerate(
                               (self._open_html, self._open_svg, self._redraw, self._re_layout)))
        for button, visible, column, padx in buttons:
            if visible:
                button.grid(row=0, column=column, padx=padx)
                button.configure(state=state)
            else:
                button.grid_forget()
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
            self._set_stage("复习卡已导出", T.OK)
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
        controls = ctk.CTkFrame(popup, fg_color="transparent")
        controls.grid(row=1, column=0, sticky="e", padx=T.PAD, pady=6)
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
            pannable = fitted.width > canvas.winfo_width() or fitted.height > canvas.winfo_height()
            canvas.configure(scrollregion=(0, 0, fitted.width, fitted.height),
                             cursor="fleur" if pannable else "")

        def set_fit(fit):
            display["fit"] = fit
            draw()

        def start_pan(event):
            if not display["fit"]:
                canvas.scan_mark(event.x, event.y)

        def pan(event):
            if not display["fit"]:
                canvas.scan_dragto(event.x, event.y, gain=1)

        def wheel(event):
            if not display["fit"]:
                scroll = canvas.xview_scroll if event.state & 1 else canvas.yview_scroll
                scroll(wheel_units(event), "units")
            return "break"

        canvas.bind("<ButtonPress-1>", start_pan)
        canvas.bind("<B1-Motion>", pan)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            canvas.bind(sequence, wheel)

        ghost_button(controls, "适合窗口", lambda: set_fit(True), height=30).pack(side="left", padx=(0, 6))
        primary_button(controls, "实际尺寸", lambda: set_fit(False), height=30,
                       font=T.font(12)).pack(side="left")
        canvas.bind("<Configure>", draw)

    def destroy(self):
        self._closing = True
        for job in (self._preview_poll, self._resize_job, self._resize_image_job, self._search_job):
            if job is not None:
                self.after_cancel(job)
        self._query.trace_remove("write", self._query_trace)
        self._executor.shutdown(wait=False, cancel_futures=True)
        super().destroy()
