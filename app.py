"""
Audio Transcriber STT — App de escritorio para transcribir audio, video y URLs
(YouTube y +1000 sitios) con Whisper local, y resumir por trozos usando
CLIs headless (claude / codex / opencode).

El motor STT lo elige core.transcriber segun la plataforma: faster-whisper
(CUDA) en Windows/Linux, whisper.cpp (Metal) en macOS.

Ejecutar:  python app.py   (o ./run.sh / run.bat)
"""
import os
from pathlib import Path
import sys
import queue
import threading
import time
import traceback
import webbrowser
from dataclasses import dataclass, replace
from hashlib import sha256
from tempfile import TemporaryDirectory
from urllib.parse import parse_qsl, urlencode, urlsplit

import customtkinter as ctk
from tkinter import filedialog, messagebox

from ui import theme as T
from ui.course_models import AIModelChooser
from ui.widgets import (PreviewCard, SourceEntry, StatusChip,
                        primary_button, ghost_button, danger_button, option_menu)
from ui.history_panel import HistoryPanel
from ui.overflow import FullTextHint, OverflowText
from ui.preferences import load_fold_state, save_fold_state
from ui.scrolling import ScrollViewport
from ui.network_settings import NetworkSettings
from ui.terminal import TerminalPanel
from ui import mdview
from ui import transcript_view
from core import downloader, exporters, media_meta, media_probe, history, video_index
from core.transcriber import (Transcriber, AVAILABLE_MODELS, DEFAULT_MODEL,
                              DEVICE_CHOICES, GPU_LABEL, BACKEND_NAME,
                              TRANSLATE_FALLBACK, gpu_available, device_label,
                              is_gpu, supports_translate)
from core import summarizer
from core.local_cache import LocalCache, inspect_local_caches, load_local_cache_preview
from core.transcription_jobs import TranscriptionOutcome, TranscriptionSource, process_sources
from core.course import input as course_input
from core.network_media import network_source_key, prepare_network_media

APP_TITLE = "AI 笔记"
PROJECT_ROOT = Path(__file__).resolve().parent
MEDIA_EXTS = [("音视频文件", "*.mp3 *.wav *.m4a *.flac *.ogg *.opus *.aac *.wma *.mp4 *.mkv *.mov *.avi *.webm *.flv *.wmv *.m4v *.mpg *.mpeg"),
              ("所有文件", "*.*")]

SOURCE_LABELS = {"Local": "音视频", "URL": "网络连接"}
TAB_TRANSCRIPT, TAB_SUMMARY, TAB_CHAT, TAB_LOG = "转录", "摘要", "问答", "日志"
SEARCH_CURRENT_TAB, SEARCH_ALL_TABS = "当前标签页", "全部标签页"
SOURCE_COLUMN_WIDTH = 500
DEVICE_OPTIONS = {"自动" if label == "Auto" else label: key for label, key in DEVICE_CHOICES.items()}

LANGUAGES = {
    "自动识别": None, "西班牙语": "es", "英语": "en", "葡萄牙语": "pt",
    "法语": "fr", "德语": "de", "意大利语": "it", "日语": "ja", "中文": "zh",
}
DETAILS = {"简要": "breve", "详细": "detallado", "完整笔记": "apuntes"}

# Idioma de salida. El mecanismo cambia segun el destino y se elige solo:
#   None -> no se traduce.
#   "en" -> tarea 'translate' del propio Whisper: gratis, misma pasada, y los
#           timestamps salen exactos. Whisper SOLO traduce hacia ingles.
#   otro -> se transcribe normal y despues se traduce con la CLI del agente.
OUTPUT_LANGS = {
    "保持原文": None, "英语": "en", "西班牙语": "es", "葡萄牙语": "pt",
    "法语": "fr", "德语": "de", "意大利语": "it", "日语": "ja",
}


def open_path(path):
    """Abre un archivo o carpeta con la app por defecto del sistema."""
    if os.name == "nt":
        os.startfile(path)  # noqa: F821  (solo existe en Windows)
    elif sys.platform == "darwin":
        import subprocess
        subprocess.Popen(["open", path])
    else:
        import subprocess
        subprocess.Popen(["xdg-open", path])

_QA_PROMPT = """根据音视频转录回答问题。

- 用简体中文回答，表达清楚具体。
- 仅依据转录内容作答。资料中没有答案时，明确说明。
- 在有帮助时，用 [mm:ss] 引用支持答案的时间点。

--- 带时间戳的转录 ---
{transcript}
--- 转录结束 ---

问题：{question}"""


@dataclass
class _SourceSelection:
    value: str = ""
    request: int = 0
    loading: bool = False
    meta: dict | None = None
    cover: object | None = None
    size_mb: float | None = None
    error: str | None = None
    status: str = "待处理"
    job_error: str = ""
    outcome: TranscriptionOutcome | None = None
    media_status: str = "pending"
    cache: LocalCache | None = None
    cache_request: object | None = None

    def select(self, value):
        self.value = value
        self.request += 1
        self.loading = False
        self.meta = self.cover = self.size_mb = self.error = None
        self.status, self.job_error, self.outcome = "待处理", "", None
        self.media_status = "pending"
        self.cache = self.cache_request = None


@dataclass(eq=False)
class _CourseJob:
    window: object
    action: str
    cancelled: threading.Event


@dataclass
class _PreparedCourse:
    staging: TemporaryDirectory
    subtitle_directory: Path
    timeline: dict
    segments: list
    assets: tuple
    directory: Path
    metadata: dict
    status: str
    resolved: tuple | None


class TranscriberApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        T.init_appearance()
        self.title(APP_TITLE)
        self.geometry("1240x780")
        self.minsize(1060, 660)
        self.configure(fg_color=T.BG)
        self._set_window_icon()

        # Estado
        self._fold_state = load_fold_state()
        self.mode = self._fold_state.source_mode
        self._sources = {mode: _SourceSelection() for mode in SOURCE_LABELS}
        self._local_files = {}
        self._source_rows = {}
        self._source_rows_mode = None
        self._probe_queue = queue.SimpleQueue()
        self._probe_closed = threading.Event()
        self._probe_thread = None
        self._ocr_probe_queue = queue.SimpleQueue()
        self._ocr_probe_thread = None
        self._cache_queue = queue.SimpleQueue()
        self._cache_thread = None
        self._cache_opening = None
        self.transcriber = Transcriber()
        self.result = None            # dict de transcripcion
        self.summary_md = None
        self.busy = False
        self.cancel_flag = False
        self._prog_mode = "determinate"
        self._status_hide_job = None
        self._search_job = None
        self._search_reveal = False
        self._sidebar_open = False
        self._result_source_ref = None
        self._result_meta = None
        self._course_window = None
        self._course_timeline = None
        self._course_originals = {}
        self._course_history_ref = None
        self._course_ref = None
        self._course_assets = ()
        self._course_metadata = None
        self._course_job = None
        self._close_after_course = False
        self._chat = []                # historial de Q&A: [(role, text)]
        self._chat_busy = False
        self.out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
        os.makedirs(self.out_dir, exist_ok=True)

        # Cola thread-safe: los hilos worker encolan actualizaciones de UI y el hilo
        # principal las ejecuta en el poller (_drain_ui). Tkinter NO es thread-safe.
        self._ui_queue = queue.Queue()
        # Coalescing de actualizaciones de alta frecuencia (streaming + progreso):
        # el worker acumula aqui y el hilo principal vuelca una sola vez por tick,
        # evitando congelar la UI en audios largos (miles de segmentos).
        self._stream_pending = queue.SimpleQueue()
        self._stream_index = None
        self._pending_progress = None  # ultima (fraccion, status)

        self._build()
        self._set_mode(self.mode)
        self.after(50, self._drain_ui)
        self.after(200, self._autopaste_url)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _set_window_icon(self):
        """
        Icono de la ventana desde assets/icon.png, si existe.

        Es best-effort a proposito: sin icono la app funciona igual, y no vale
        la pena que un PNG faltante o un Tk sin soporte impida arrancar.
        """
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "assets", "icon.png")
        if not os.path.isfile(path):
            return
        try:
            from PIL import Image, ImageTk
            img = Image.open(path).convert("RGBA")
            img.thumbnail((512, 512))
            self._icon_img = ImageTk.PhotoImage(img)   # hay que retener la ref
            self.iconphoto(True, self._icon_img)
        except Exception:
            pass

    # ---------------- construccion de UI ----------------
    def _build(self):
        self.configure(fg_color=T.BG)
        self.grid_columnconfigure(0, weight=0, minsize=SOURCE_COLUMN_WIDTH)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=1)   # fila 0 = topbar, fila 1 = linea

        # --- Barra superior (54px) + linea divisoria ---
        top = ctk.CTkFrame(self, fg_color=T.BG, corner_radius=0, height=T.TOPBAR_H)
        top.grid(row=0, column=0, columnspan=2, sticky="we")
        top.grid_propagate(False)
        top.grid_columnconfigure(1, weight=1)

        self.btn_history = ctk.CTkButton(
            top, text="☰  历史记录", width=104, height=28, font=T.settings_font(),
            corner_radius=T.RADIUS_BTN, fg_color="transparent", hover_color=T.BG_SUBTLE,
            text_color=T.TEXT, border_width=1, border_color=T.BORDER,
            command=self._toggle_history)
        self.btn_history.grid(row=0, column=0, padx=(T.PAD, 14), pady=13)

        status = ctk.CTkFrame(top, fg_color="transparent")
        status.grid(row=0, column=1, sticky="ew", padx=(0, 12))
        status.grid_columnconfigure(0, weight=1)
        self.stage_label = ctk.CTkLabel(status, text="", width=1, height=18,
                                        font=T.settings_font(), anchor="w")
        self.stage_label.grid(row=0, column=0, sticky="ew")
        self._stage_text = OverflowText(self.stage_label, padding=0)
        self.progress_txt = ctk.CTkLabel(status, text="", height=18, font=T.mono(11),
                                         text_color=T.TEXT_MUTED, anchor="e")
        self.progress_txt.grid(row=0, column=1, sticky="e", padx=(6, 0))
        self.progress = ctk.CTkProgressBar(status, height=2, corner_radius=0,
                                           progress_color=T.OK, fg_color=T.BORDER)
        self.progress.set(0)

        chips = ctk.CTkFrame(top, fg_color="transparent")
        chips.grid(row=0, column=2, sticky="e", padx=(0, T.PAD))
        self.device_badge = StatusChip(
            chips, text=GPU_LABEL if gpu_available() else "CPU",
            state="ok" if gpu_available() else "pend")
        self.device_badge.grid(row=0, column=0, padx=(0, 6))
        StatusChip(chips, text=BACKEND_NAME, state="none").grid(row=0, column=1)

        line = ctk.CTkFrame(self, height=1, fg_color=T.BORDER, corner_radius=0)
        line.grid(row=1, column=0, columnspan=2, sticky="we")

        source_panel = self._build_left()
        self._build_right()
        self.sidebar = HistoryPanel(source_panel, on_open=self._open_history, on_delete=self._history_deleted)
        self.bind("<Button-1>", self._dismiss_history_on_click, add="+")
        self.bind("<Escape>", self._hide_history, add="+")

    def _build_left(self):
        left = ctk.CTkFrame(self, fg_color=T.BG, border_width=2, border_color=T.BORDER,
                            corner_radius=T.RADIUS)
        left.grid(row=2, column=0, sticky="nsew", padx=(T.PAD, 8), pady=(T.PAD, T.PAD))
        left.grid_columnconfigure(0, weight=1)
        gutter = 10
        r = 0
        sections = self._source_layout = {}

        # Selector de modo
        # Segmentado a la macOS: pastilla blanca sobre riel gris. CTk usa un solo
        # text_color para ambos estados, asi que el seleccionado NO puede ser negro
        # (quedaria texto negro sobre negro): se distingue por elevacion, no por color.
        mode_by_label = {label: mode for mode, label in SOURCE_LABELS.items()}
        self.mode_seg = ctk.CTkSegmentedButton(
            left, values=list(mode_by_label),
            command=lambda label: self._set_mode(mode_by_label[label], remember=True),
            font=T.settings_font(), selected_color=T.BG, selected_hover_color=T.BG,
            unselected_color=T.BG_SUBTLE, unselected_hover_color=T.BG_CARD,
            fg_color=T.BG_SUBTLE, text_color=T.TEXT, text_color_disabled=T.TEXT_FAINT,
            corner_radius=T.RADIUS_BTN, border_width=2, height=34,
        )
        self.mode_seg.set(SOURCE_LABELS[self.mode])
        self.mode_seg.grid(row=r, column=0, sticky="we", padx=gutter, pady=(gutter, 8)); r += 1

        self._local_input = ctk.CTkFrame(left, fg_color="transparent")
        sections[self._local_input] = dict(row=r, padx=gutter, pady=(0, 8))
        self._local_entry, self._local_button = self._source_input(
            self._local_input, "选择音视频文件", "浏览", editable=False,
        )
        self._url_input = ctk.CTkFrame(left, fg_color="transparent")
        sections[self._url_input] = sections[self._local_input]
        self._url_entry, self._url_button = self._source_input(
            self._url_input, "粘贴网络地址", "加载链接", editable=True,
        )
        self.input_entry, self.input_btn = self._url_entry, self._url_button
        r += 1

        self._file_list = ScrollViewport(left, fg_color=T.BG, border_width=2,
                                         border_color=T.BORDER, corner_radius=T.RADIUS)
        self._file_list.grid(row=r, column=0, sticky="nsew", padx=gutter, pady=(0, 8))
        left.grid_rowconfigure(r, weight=1, minsize=48)
        self._file_list.content.grid_columnconfigure(0, weight=1)
        self._file_list._scroll_canvas.bind("<Delete>", self._remove_focused_file, add="+")
        self._empty_files = ctk.CTkLabel(self._file_list.content, text="", font=T.settings_font(),
                                         text_color=T.TEXT_MUTED, anchor="w")
        r += 1

        self._connection_box = ctk.CTkFrame(left, fg_color=T.BG, corner_radius=T.RADIUS,
                                             border_width=2, border_color=T.BORDER)
        sections[self._connection_box] = dict(row=r, padx=gutter, pady=(0, 8))
        self._connection_box.grid_columnconfigure(0, weight=1)
        self._connection_heading = ghost_button(self._connection_box, "连接设置 ▾", self._toggle_connection,
                                                height=26, font=T.settings_font())
        self._connection_heading.grid(row=0, column=0, sticky="w", padx=gutter, pady=5)
        self._connection_body = ctk.CTkFrame(self._connection_box, fg_color="transparent")
        sections[self._connection_body] = dict(row=1, padx=gutter, pady=(0, 8))
        self._connection_body.grid_columnconfigure(0, weight=1)
        self._network_settings = NetworkSettings(
            self._connection_body,
            advanced_expanded=self._fold_state.download_advanced,
            on_advanced_change=self._remember_download_advanced,
        )
        self._network_settings.grid(row=0, column=0, sticky="ew")
        r += 1

        # Opciones
        settings_box = ctk.CTkFrame(left, fg_color=T.BG, corner_radius=T.RADIUS,
                                    border_width=2, border_color=T.BORDER)
        settings_box.grid(row=r, column=0, sticky="ew", padx=gutter, pady=(0, 8)); r += 1
        settings_box.grid_columnconfigure(0, weight=1)
        self._settings_heading = ghost_button(settings_box, "转录设置 ▾", self._toggle_transcription_settings,
                                              height=26, font=T.settings_font())
        self._settings_heading.grid(row=0, column=0, sticky="w", padx=gutter, pady=5)
        opt = self._transcription_body = ctk.CTkFrame(settings_box, fg_color="transparent")
        sections[opt] = dict(row=1, padx=6, pady=(0, 5))
        opt.grid_columnconfigure(1, weight=1)

        self.model_var = ctk.StringVar(value=DEFAULT_MODEL)
        self.lang_var = ctk.StringVar(value="自动识别")
        self.outlang_var = ctk.StringVar(value="保持原文")
        self.device_var = ctk.StringVar(value="自动")
        self._opt_row(opt, 1, "转录模型", self.model_var, AVAILABLE_MODELS)
        self._opt_row(opt, 2, "识别语言", self.lang_var, list(LANGUAGES.keys()))
        self._opt_row(opt, 3, "输出语言", self.outlang_var,
                      list(OUTPUT_LANGS.keys()))
        self._opt_row(opt, 4, "运行设备", self.device_var, list(DEVICE_OPTIONS))

        # Resumen
        sum_row = ctk.CTkFrame(opt, fg_color="transparent")
        sum_row.grid(row=5, column=0, columnspan=2, sticky="we", padx=T.PAD, pady=(6, 4))
        sum_row.grid_columnconfigure(1, weight=1)
        self.summarize_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(sum_row, text="生成摘要", variable=self.summarize_var,
                      font=T.settings_font(), text_color=T.TEXT, progress_color=T.PRIMARY,
                      fg_color=T.BG_CARD, button_color=T.BG, button_hover_color=T.BG,
                      command=self._toggle_summary_settings).grid(row=0, column=0, sticky="w")
        self._ai_choice = AIModelChooser(sum_row, on_change=self._show_course_ai, on_log=self._log)
        self._ai_choice.grid(row=0, column=1, sticky="e")

        # Nivel de detalle del resumen
        ctk.CTkLabel(sum_row, text="摘要详略", font=T.settings_font(), text_color=T.TEXT_MUTED).grid(
            row=1, column=0, sticky="w", pady=(8, 0))
        self.detail_var = ctk.StringVar(value="详细")
        self.detail_menu = option_menu(sum_row, list(DETAILS.keys()), self.detail_var, width=180)
        self.detail_menu.grid(row=1, column=1, sticky="e", pady=(8, 0))
        ctk.CTkLabel(opt, text="", height=2).grid(row=6, column=0)

        # Acciones. Un solo boton primario: el que la mayoria va a apretar.
        act = ctk.CTkFrame(left, fg_color="transparent")
        act.grid(row=r, column=0, sticky="we", padx=gutter, pady=(0, gutter)); r += 1
        act.grid_columnconfigure((0, 1), weight=1)
        self.btn_transcribe = ghost_button(
            act, "仅转录", lambda: self._start(do_summary=False),
            height=44, font=T.settings_font())
        self.btn_transcribe.grid(row=0, column=0, sticky="we", padx=(0, 6))
        self.btn_full = primary_button(
            act, "转录并生成摘要", lambda: self._start(do_summary=True),
            height=44, font=T.font(14, "bold"))
        self.btn_full.grid(row=0, column=1, sticky="we", padx=(6, 0))
        self.btn_cancel = danger_button(act, "取消", self._cancel, height=44)
        course_slot = ctk.CTkFrame(act, height=44, fg_color="transparent")
        course_slot.grid(row=1, column=0, columnspan=2, sticky="ew")
        course_slot.grid_propagate(False)
        course_slot.grid_columnconfigure(0, weight=1)
        self.btn_course = ghost_button(course_slot, "AI 笔记生成器", self._open_course,
                                       height=38, font=T.settings_font())
        self.btn_course.grid(row=0, column=0, sticky="ew", pady=(6, 0))
        self._sync_actions()
        return left

    def _source_input(self, parent, placeholder, label, *, editable):
        parent.grid_columnconfigure(0, weight=1)
        entry = SourceEntry(parent, font=T.settings_font(), height=34, fg_color=T.BG, text_color=T.TEXT,
                            border_color=T.BORDER, border_width=2, corner_radius=T.RADIUS_BTN,
                            placeholder_text=placeholder, placeholder_text_color=T.TEXT_FAINT,
                            on_change=self._on_source_input_change if editable else None, copy_full=True)
        entry.configure(state="normal" if editable else "readonly")
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        entry.bind("<Return>", lambda _event: self._primary_input_action())
        button = ghost_button(parent, label, self._primary_input_action, height=34, width=94,
                              font=T.settings_font())
        button.grid(row=0, column=1)
        return entry, button

    def _toggle_connection(self):
        connection = not self._fold_state.connection
        self._remember_folds(connection=connection, network_transcription=False)

    def _toggle_transcription_settings(self):
        if self.mode == "Local":
            self._remember_folds(local_transcription=not self._fold_state.local_transcription)
        else:
            network_transcription = not self._fold_state.network_transcription
            self._remember_folds(connection=False, network_transcription=network_transcription)

    def _remember_download_advanced(self, expanded):
        self._remember_folds(download_advanced=expanded)

    def _remember_folds(self, **changes):
        self._fold_state = replace(self._fold_state, **changes)
        self._apply_source_sections()
        self._save_ui_state()

    def _save_ui_state(self):
        try:
            save_fold_state(self._fold_state)
        except OSError as exc:
            self._log(f"无法保存界面设置：{exc}")

    def _apply_source_sections(self):
        local = self.mode == "Local"
        folds = self._fold_state
        transcription = folds.local_transcription if local else folds.network_transcription
        for widget, visible in ((self._local_input, local),
                                (self._url_input, not local),
                                (self._connection_box, not local),
                                (self._connection_body, not local and folds.connection),
                                (self._transcription_body, transcription)):
            if visible:
                widget.grid(column=0, sticky="ew", **self._source_layout[widget])
            else:
                # CustomTkinter restores its last grid call on a DPI change.
                widget.grid_forget()
        self._connection_heading.configure(text="连接设置 ▴" if folds.connection else "连接设置 ▾")
        self._settings_heading.configure(text="转录设置 ▴" if transcription else "转录设置 ▾")

    def _opt_row(self, parent, row, label, var, values):
        ctk.CTkLabel(parent, text=label, font=T.settings_font(), text_color=T.TEXT_MUTED).grid(
            row=row, column=0, sticky="w", padx=(T.PAD, 8), pady=4)
        menu = option_menu(parent, values, var, width=220)
        menu.grid(row=row, column=1, sticky="e", padx=(0, T.PAD), pady=4)
        return menu

    def _sync_actions(self):
        """
        El texto del boton refleja lo que va a pasar. Un boton que siempre dice
        lo mismo desperdicia el mejor lugar de la interfaz.
        """
        self.btn_course.configure(state="normal" if self._course_source() and not self.busy else "disabled")
        if self.busy:
            return
        ready = (bool(self._sources["URL"].value.strip()) if self.mode == "URL"
                 else bool(self._local_files))
        self.btn_full.configure(
            text="转录并生成摘要" if ready else "请先选择来源",
            state="normal" if ready else "disabled")
        self.btn_transcribe.configure(state="normal" if ready else "disabled")

    def _build_right(self):
        right = ctk.CTkFrame(self, fg_color="transparent")
        right.grid(row=2, column=1, sticky="nsew", padx=(8, T.PAD), pady=(T.PAD, T.PAD))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        search = ctk.CTkFrame(right, fg_color="transparent")
        search.grid(row=0, column=0, sticky="we", pady=(0, T.GAP))
        search.grid_columnconfigure(0, weight=1)
        self.search_entry = SourceEntry(
            search, placeholder_text="搜索结果",
            placeholder_text_color=T.TEXT_FAINT, text_color=T.TEXT,
            font=T.settings_font(), height=32, fg_color=T.BG, border_color=T.BORDER,
            border_width=2, corner_radius=T.RADIUS_BTN,
            on_change=lambda: self._schedule_search(reveal=True))
        self.search_entry.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self.search_entry.bind("<Return>", lambda _event: self._search_next())
        self.search_entry.bind("<Shift-Return>", lambda _event: self._search_prev())
        self.search_scope = ctk.StringVar(value=SEARCH_CURRENT_TAB)
        self.search_scope_menu = option_menu(
            search, [SEARCH_CURRENT_TAB, SEARCH_ALL_TABS], self.search_scope, width=110, height=32,
            command=lambda _value: self._schedule_search(reveal=True))
        self.search_scope_menu.grid(row=0, column=1, padx=(0, 8))
        self.search_count = ctk.CTkLabel(search, text="", font=T.settings_font(11),
                                         text_color=T.TEXT_MUTED, width=108, anchor="e")
        self.search_count.grid(row=0, column=2, padx=(0, 8))
        self.search_next_btn = ghost_button(search, "下一处", self._search_next, height=32, width=64,
                                            state="disabled", font=T.settings_font())
        self.search_next_btn.grid(row=0, column=3)

        # Tabs de salida
        self.tabs = ctk.CTkTabview(
            right, fg_color=T.BG, border_width=2, border_color=T.BORDER,
            corner_radius=T.RADIUS,
            segmented_button_selected_color=T.BG,
            segmented_button_selected_hover_color=T.BG,
            segmented_button_unselected_color=T.BG_SUBTLE,
            segmented_button_unselected_hover_color=T.BG_CARD,
            segmented_button_fg_color=T.BG_SUBTLE,
            segmented_button_font=T.settings_font(),
            text_color=T.TEXT, text_color_disabled=T.TEXT_FAINT,
            command=lambda: self._schedule_search(reveal=True),
        )
        self.tabs.grid(row=1, column=0, sticky="nsew")
        for name in (TAB_TRANSCRIPT, TAB_SUMMARY, TAB_CHAT, TAB_LOG):
            self.tabs.add(name)
        self.txt_transcript = self._make_textbox(self.tabs.tab(TAB_TRANSCRIPT))
        self.txt_summary = self._make_textbox(self.tabs.tab(TAB_SUMMARY))
        self.terminal = self._build_log_tab(self.tabs.tab(TAB_LOG))
        self.txt_log = self.terminal.textbox
        self._build_chat_tab(self.tabs.tab(TAB_CHAT))
        self._search = {
            tab: transcript_view.SearchController(textbox, on_change=lambda name=tab: self._search_document_changed(name))
            for tab, textbox in ((TAB_TRANSCRIPT, self.txt_transcript), (TAB_SUMMARY, self.txt_summary),
                                 (TAB_CHAT, self.txt_chat), (TAB_LOG, self.txt_log))
        }

        exp = ctk.CTkFrame(right, fg_color="transparent")
        exp.grid(row=2, column=0, sticky="we", pady=(T.GAP, 0))
        specs = [
            ("文本 .txt", lambda: self._export("txt")),
            ("字幕 .srt", lambda: self._export("srt")),
            ("摘要 .md", lambda: self._export("md")),
            ("摘要 .pdf", lambda: self._export("pdf")),
            ("视频包", self._export_video_package),
            ("复制", self._copy_active),
            ("打开目录", self._open_out_dir),
        ]
        for col, (label, cmd) in enumerate(specs):
            exp.grid_columnconfigure(col, weight=1)
            ghost_button(exp, label, cmd, height=32, width=1).grid(
                row=0, column=col, sticky="ew", padx=(3 if col else 0, 0))

    def _build_log_tab(self, tab):
        """El registro va en un terminal: es lo que se mira mientras algo corre."""
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)
        term = TerminalPanel(tab, title="运行日志")
        term.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        return term

    def _build_chat_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)
        self.txt_chat = ctk.CTkTextbox(
            tab, font=T.font(12), wrap="word", fg_color=T.BG,
            text_color=T.TEXT, border_width=0, undo=False, activate_scrollbars=False,
            scrollbar_button_color=T.BG_CARD, scrollbar_button_hover_color=T.BORDER_HOV)
        self.txt_chat.grid(row=0, column=0, columnspan=2, sticky="nsew", padx=10, pady=10)
        self.txt_chat.configure(state="disabled")

        inp = ctk.CTkFrame(tab, fg_color="transparent")
        inp.grid(row=1, column=0, sticky="we", padx=10, pady=(0, 10))
        inp.grid_columnconfigure(0, weight=1)
        self.chat_entry = SourceEntry(
            inp, placeholder_text="例如：讲者提到了哪些工具？",
            placeholder_text_color=T.TEXT_FAINT, text_color=T.TEXT,
            font=T.settings_font(), height=38, fg_color=T.BG, border_color=T.BORDER,
            border_width=1, corner_radius=T.RADIUS_BTN)
        self.chat_entry.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self.chat_entry.bind("<Return>", lambda e: self._chat_send())
        self.chat_send_btn = primary_button(inp, "提问", self._chat_send,
                                            height=38, width=110)
        self.chat_send_btn.grid(row=0, column=1)
        self._render_chat()

    def _make_textbox(self, parent, mono=False):
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)
        # undo=False evita construir la pila de undo en cada insercion (mas rapido
        # con textos largos). El texto se divide en muchas lineas cortas (ver
        # _finalize_transcript / streaming) para que Tk no tenga que re-envolver una
        # sola linea logica gigante en cada scroll (causa principal del lag).
        tb = ctk.CTkTextbox(parent, font=T.mono(12) if mono else T.font(12), wrap="word",
                            activate_scrollbars=False,
                            fg_color=T.BG, text_color=T.TEXT, border_width=0, undo=False,
                            scrollbar_button_color=T.BG_CARD,
                            scrollbar_button_hover_color=T.BORDER_HOV)
        tb.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        tb.configure(state="disabled")
        return tb

    # ---------------- helpers de UI (thread-safe) ----------------
    def _drain_ui(self):
        """Ejecuta en el hilo principal las tareas de UI encoladas por los workers."""
        # 1) Tareas puntuales de la cola (baja frecuencia)
        try:
            while True:
                fn = self._ui_queue.get_nowait()
                try:
                    fn()
                except Exception:
                    pass
        except queue.Empty:
            pass

        # 2) Volcado coalescido de la transcripcion en vivo (una sola insercion/tick)
        pending = []
        try:
            while True:
                index, text = self._stream_pending.get_nowait()
                if index == self._stream_index:
                    pending.append(text + "\n")
        except queue.Empty:
            pass
        if pending:
            self._append_text(self.txt_transcript, "".join(pending))

        # 3) Progreso: aplicar solo el ultimo valor
        if self._pending_progress is not None:
            frac, status = self._pending_progress
            self._pending_progress = None
            self._apply_progress(frac, status)

        try:
            self.after(50, self._drain_ui)
        except Exception:
            pass

    def _enqueue(self, fn):
        """Encola un callable de cero argumentos para ejecutarse en el hilo principal."""
        self._ui_queue.put(fn)

    def _ui(self, fn, *args):
        self._enqueue(lambda: fn(*args))

    def _set_text(self, tb, text):
        tb.configure(state="normal")
        tb.delete("1.0", "end")
        tb.insert("1.0", text)
        tb.configure(state="disabled")

    def _append_text(self, tb, text):
        tb.configure(state="normal")
        tb.insert("end", text)
        if not self._searching_tab(TAB_TRANSCRIPT):
            tb.see("end")
        tb.configure(state="disabled")

    def _log(self, msg):
        # El terminal colorea cada linea segun su nivel (ok / aviso / error).
        self._ui(self._append_log, msg.rstrip() + "\n")

    def _append_log(self, text):
        self.terminal.append(text, follow=not self._searching_tab(TAB_LOG))

    def _stage(self, text, color=None):
        self._ui(self._set_stage, text, color or T.TEXT)

    def _set_stage(self, text, color=T.TEXT, *, persistent=False):
        if self._status_hide_job is not None:
            self.after_cancel(self._status_hide_job)
            self._status_hide_job = None
        self.stage_label.configure(text_color=color)
        self._stage_text.set(text)
        if text and not (self.busy or persistent or color == T.ERR):
            self._status_hide_job = self.after(5000, self._hide_stage)

    def _hide_stage(self):
        self._status_hide_job = None
        self._stage_text.set("")

    def _progress(self, frac, status=None):
        # Solo guarda el ultimo valor; _drain_ui lo aplica (coalescing).
        self._pending_progress = (frac, status)

    def _apply_progress(self, frac, status):
        if not self.busy or self._cancelled():
            return
        if frac is None:
            if self._prog_mode != "indeterminate":
                self._prog_mode = "indeterminate"
                self.progress.configure(mode="indeterminate")
                self.progress.start()
            self.progress_txt.configure(text="")
        else:
            if self._prog_mode == "indeterminate":
                self._prog_mode = "determinate"
                self.progress.stop()
                self.progress.configure(mode="determinate")
            frac = max(0.0, min(1.0, frac))
            self.progress.set(frac)
            self.progress_txt.configure(text=f"{frac:.0%}")
        if status:
            self._set_stage(status)

    # ---------------- 来源选择 ----------------
    def _set_mode(self, mode, *, remember=False):
        if mode != self.mode:
            self._cache_opening = None
            self._close_course()
            self._course_history_ref = None
        self.mode = mode
        self.mode_seg.set(SOURCE_LABELS[mode])
        if mode == "URL":
            self.input_entry, self.input_btn = self._url_entry, self._url_button
            self.input_entry.set(self._sources[mode].value)
        else:
            self.input_entry, self.input_btn = self._local_entry, self._local_button
            self._update_local_input()
        self._apply_source_sections()
        self._render_source()
        self._toggle_summary_settings()
        self._sync_actions()
        if remember and self._fold_state.source_mode != mode:
            self._fold_state = replace(self._fold_state, source_mode=mode)
            self._save_ui_state()

    def _update_local_input(self):
        path = self._sources["Local"].value
        count = len(self._local_files)
        if not path and count == 1:
            path = next(iter(self._local_files.values())).value
        hint = f"已添加 {count} 个文件，点击查看路径" if count > 1 else "选择音视频文件"
        self._local_entry.configure(placeholder_text=hint)
        self._local_entry.set(path)

    def _on_source_input_change(self):
        if self.mode != "URL":
            return
        source = self._sources["URL"]
        raw = self._url_entry.get()
        if source.value == raw:
            return
        if source.value.strip() == raw.strip():
            source.value = raw
        else:
            self._close_course()
            self._course_history_ref = None
            source.select(raw)
            self._network_settings.set_metadata(None)
        self._render_source()
        self._sync_actions()

    def _render_source(self):
        self._render_file_list()
        self._show_source_status()

    def _show_source_status(self):
        source = self._sources[self.mode]
        value = source.value.strip()
        missing = bool(value and self.mode != "URL" and not os.path.isfile(source.value))
        if self.busy:
            return
        if missing:
            self._set_stage("原路径中的文件已不存在，请重新选择。", T.PEND)
        elif source.error:
            self._set_stage(source.error, T.ERR)
        elif source.loading:
            self._set_stage("正在读取来源信息…", persistent=True)
        else:
            self._set_stage("")

    def _render_file_list(self):
        mode = self.mode
        active = self._sources[mode]
        if mode == "URL":
            entries = {"URL": active} if active.value.strip() else {}
        else:
            entries = self._local_files
        if mode != self._source_rows_mode:
            for row, *_ in self._source_rows.values():
                row.destroy()
            self._source_rows.clear()
            self._source_rows_mode = mode
            self._file_list.scroll_to_top()
        for key in self._source_rows.keys() - entries.keys():
            row, *_ = self._source_rows.pop(key)
            row.destroy()
        if not entries:
            hint = "请粘贴网络链接。" if mode == "URL" else "点击浏览，可选择一个或多个文件。"
            self._empty_files.configure(text=hint)
            self._empty_files.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
            return
        self._empty_files.grid_forget()
        for index, (key, source) in enumerate(entries.items()):
            if key not in self._source_rows:
                self._source_rows[key] = self._make_source_row(mode, key)
            row = self._source_rows[key][0]
            row.grid(row=index, column=0, sticky="ew", padx=4, pady=(4, 0))
            self._paint_source_row(key, source)

    def _paint_source_row(self, key, source):
        row, card, remove, dot, displayed = self._source_rows[key]
        selected = source is self._sources[self.mode]
        meta = source.meta or {}
        title = meta.get("title") or (source.value.strip() if self.mode == "URL" else Path(source.value).name)
        status = "正在读取来源信息…" if source.loading and source.status == "待处理" else source.status
        if self.mode == "Local" and source.status == "待处理" and not self.busy:
            status = self._cache_status(source) or status
        detail = " · ".join(part for part in (status, source.job_error or source.error) if part)
        duration, platform = meta.get("duration"), meta.get("platform") or self.mode
        values = (title, duration, platform, id(source.cover), detail, selected,
                  source.media_status, meta.get("ocr_status"), self.busy)
        if values == displayed:
            return
        if displayed is None or values[:5] != displayed[:5]:
            card.show_full(title=title, duration=duration, platform=platform, cover=source.cover, detail=detail)
        card.configure(border_color=T.PRIMARY if selected else T.BORDER,
                       border_width=2 if selected else 1)
        if dot is not None:
            color, message = self._media_status(source)
            dot.configure(text_color=color)
            dot.status_message = message
        if remove is not None:
            remove.configure(state="disabled" if self.busy else "normal")
        self._source_rows[key] = (row, card, remove, dot, values)

    @staticmethod
    def _cache_status(source):
        if source.cache_request is not None:
            return "正在检查缓存…"
        cache = source.cache
        if cache is None:
            return ""
        labels = ["有转录记录"] if cache.history_id else []
        if cache.has_evidence:
            labels.append("有笔记证据")
        elif cache.has_subtitles:
            labels.append("有缓存字幕")
        return " · ".join(labels) or "暂无可用缓存"

    @staticmethod
    def _media_status(source):
        return {
            "embedded": ("#20814F", "有可用的内嵌文字字幕。"),
            "hard": ("#A47B10", "疑似硬字幕，可作为笔记画面证据。"),
            "speech": ("#C56119", "可通过音轨识别语音。" + (
                "硬字幕 OCR 不可用。" if (source.meta or {}).get("ocr_status") == "unavailable"
                else "抽样未检出硬字幕。" if (source.meta or {}).get("has_video") else "")),
            "visual": ("#8A8F96", "仅有可解码的画面，可选帧生成笔记。"),
            "invalid": ("#C73D3D", "文件无法读取或解码。"),
            "pending": ("#8A8F96", "正在探测媒体和字幕。"),
        }[source.media_status]

    def _make_source_row(self, mode, key):
        row = ctk.CTkFrame(self._file_list.content, fg_color="transparent")
        row.grid_columnconfigure(1, weight=1)
        card = PreviewCard(row)
        card.grid(row=0, column=1, sticky="ew")
        remove = dot = None
        if mode != "URL":
            dot = ctk.CTkLabel(row, text="●", font=T.font(12), width=16)
            dot.grid(row=0, column=0, padx=(1, 5))
            dot.status_message = "正在探测媒体和字幕。"
            dot.status_hint = FullTextHint(dot, lambda: dot.status_message)
            remove = ghost_button(row, "移除", width=42, height=27)
            remove.grid(row=0, column=2, padx=(4, 0))
        self._file_list.bind_row(row, lambda: self._activate_source_row(mode, key),
                                 exclude=(remove,) if remove is not None else ())
        if remove is not None:
            self._file_list.bind_row(remove, lambda: self._remove_source(mode, key))
        return row, card, remove, dot, None

    def _activate_source_row(self, mode, key):
        if self.busy or mode != self.mode:
            return
        if mode == "Local":
            source = self._local_files.get(key)
            if source is None:
                return
        else:
            source = self._sources[mode]
        if source.cache_request is not self._cache_opening:
            self._cache_opening = None
        # History and prepared notes can show a result before this row runs a job.
        keep_result = self.result is not None and self._source_matches_reference(
            mode, source, self._result_source_ref, self._result_meta,
        )
        if self._course_window is not None and not self._source_matches_reference(
            mode, source, self._course_ref, self._course_metadata,
        ):
            self._close_course()
        if not keep_result:
            self._course_history_ref = None
        self._sources[mode] = source
        self.input_entry.set(source.value)
        self._render_source()
        self._sync_actions()
        if keep_result:
            return
        if source.outcome and source.outcome.result is not None:
            self._show_outcome(source.outcome)
            self._set_stage(f"{source.status}：{source.outcome.meta.get('title') or Path(source.value).name}",
                            T.ERR if source.job_error else T.OK)
        else:
            self._clear_transcription()
            if mode == "Local":
                if source.cache_request is not None:
                    self._cache_opening = source.cache_request
                elif source.cache and (source.cache.history_id or source.cache.has_text):
                    self._check_local_caches(((key, source),), preview=True)

    def _source_matches_reference(self, mode, source, reference, metadata):
        if not source.value.strip() or not reference or not reference[1]:
            return False
        kind, target = reference
        if mode == "Local":
            return kind in ("audio", "video") and self._same_source(source.value, target)
        if kind != "url":
            return False
        address = source.value.strip()
        metadata = metadata or {}
        if address in (target, metadata.get("source")):
            return True
        selected_key = network_source_key(source.meta, address)
        reference_key = metadata.get("network_source_key") or network_source_key(metadata, target)
        return bool(selected_key and selected_key == reference_key)

    def _remove_source(self, mode, key):
        if mode == self.mode == "Local":
            self._remove_local_files({key})

    def _remove_focused_file(self, _event):
        if self.mode == "Local" and self._sources["Local"].value and not self.busy:
            self._remove_source("Local", self._path_key(self._sources["Local"].value))
            return "break"

    def _remove_local_files(self, keys):
        if self.busy or self.mode != "Local":
            return
        focused = self._sources["Local"]
        for key in tuple(keys):
            removed = self._local_files.pop(key, None)
            if removed:
                removed.request += 1
                if removed.cache_request is self._cache_opening:
                    self._cache_opening = None
                removed.cache_request = None
        if focused.value and self._path_key(focused.value) not in self._local_files:
            if self._source_matches_reference("Local", focused, self._course_ref, self._course_metadata):
                self._close_course()
            if self._source_matches_reference("Local", focused, self._course_history_ref, self._result_meta):
                self._course_history_ref = None
            if self._source_matches_reference("Local", focused, self._result_source_ref, self._result_meta):
                self._clear_transcription()
            self._sources["Local"] = _SourceSelection()
        self._update_local_input()
        self._render_source()
        self._sync_actions()

    def _primary_input_action(self):
        if self.busy:
            return
        if self.mode == "URL":
            url = self._sources["URL"].value.strip()
            if not url:
                messagebox.showwarning(APP_TITLE, "请先粘贴网络链接。")
                return
            self._close_course()
            self._course_history_ref = None
            self._probe_source("URL", self._sources["URL"])
        else:
            self._browse_file()

    def _browse_file(self):
        paths = filedialog.askopenfilenames(title="选择音视频文件", filetypes=MEDIA_EXTS)
        if not paths:
            return
        files = self._local_files
        admitted = {}
        for path in paths:
            key = self._path_key(path)
            source = files.get(key)
            if source is None:
                source = _SourceSelection(value=path)
                files[key] = source
                self._probe_source("Local", source)
            if source.cache_request is None:
                admitted[key] = source
        self._check_local_caches(admitted.items())
        self.input_btn.focus_set()
        self._update_local_input()
        self._render_source()
        self._sync_actions()

    def _check_local_caches(self, rows, *, preview=False):
        requests = []
        for key, source in rows:
            if source.cache_request is self._cache_opening:
                self._cache_opening = None
            token = source.cache_request = object()
            requests.append((key, source, source.value, token))
            if preview:
                self._cache_opening = token
            if self.mode == "Local" and key in self._source_rows:
                self._paint_source_row(key, source)
        if not requests:
            return
        self._cache_queue.put((requests, preview))
        if self._cache_thread is None:
            self._cache_thread = threading.Thread(target=self._read_local_caches, daemon=True)
            self._cache_thread.start()

    def _read_local_caches(self):
        while not self._probe_closed.is_set():
            job = self._cache_queue.get()
            if job is None or self._probe_closed.is_set():
                return
            requests, open_preview = job
            requests = [item for item in requests if item[1].cache_request is item[3]]
            if not requests:
                continue
            preview = None
            try:
                paths = [value for _, _, value, _ in requests]
                if open_preview:
                    preview = load_local_cache_preview(paths[0], self.out_dir, cancel_check=self._probe_closed.is_set)
                    caches = {paths[0]: preview.cache}
                else:
                    caches = inspect_local_caches(paths, self.out_dir, cancel_check=self._probe_closed.is_set)
            except InterruptedError:
                continue
            except Exception as error:
                self._log(f"无法检查本地缓存：{error}")
                caches = {}
            for key, source, value, token in requests:
                self._ui(self._finish_local_cache, key, source, token, caches.get(value), preview)

    def _finish_local_cache(self, key, source, token, cache, preview):
        if self._local_files.get(key) is not source or source.cache_request is not token:
            return
        source.cache_request = None
        if cache is not None:
            try:
                current_stamp = course_input.source_identity(source.value)
            except (OSError, ValueError, RuntimeError):
                current_stamp = None
            if current_stamp != cache.source_stamp:
                cache = None
        source.cache = cache
        if self.mode == "Local" and key in self._source_rows:
            self._paint_source_row(key, source)
        if self._cache_opening is token:
            self._cache_opening = None
            if cache and self.mode == "Local" and not self.busy and self._sources["Local"] is source:
                if preview is not None:
                    self._show_cached_source(source, preview)
                elif cache.history_id or cache.has_text:
                    self._check_local_caches(((key, source),), preview=True)

    def _show_cached_source(self, source, preview):
        meta = source.meta or {}
        saved = preview.history_job
        cached_kind = saved["meta"].get("kind") if saved else preview.note_kind
        kind = str(meta.get("kind") or cached_kind or "").lower()
        if kind not in ("audio", "video"):
            kind = "video" if Path(source.value).suffix.lower() in media_meta.VIDEO_EXTS else "audio"
        ref = kind, source.value
        if saved:
            self._show_history_result(saved, source_ref=ref)
        elif preview.note_segments:
            segments = preview.note_segments
            duration = preview.note_duration or meta.get("duration") or max(cue["end"] for cue in segments)
            self._show_course_transcript(ref, segments, duration, meta.get("title"), meta)
            self._select_result_tab(TAB_TRANSCRIPT)
            self._set_stage("已打开笔记缓存中的转录", T.OK)

    def _probe_source(self, mode, source):
        value = source.value.strip() if mode == "URL" else source.value
        source.request += 1
        source.loading = True
        source.error = None
        source.media_status = "pending"
        args = (mode, source, value, source.request)
        if mode == "URL":
            self._render_source()
            self._sync_actions()
            threading.Thread(target=self._probe_source_worker, args=args, daemon=True).start()
            return
        self._probe_queue.put(args)
        if self._probe_thread is None:
            self._probe_thread = threading.Thread(target=self._load_file_metadata, daemon=True)
            self._probe_thread.start()

    def _load_file_metadata(self):
        while not self._probe_closed.is_set():
            args = self._probe_queue.get()
            if args is None or self._probe_closed.is_set():
                return
            self._probe_source_worker(*args)

    @staticmethod
    def _read_source(mode, value, *, cancel_check=None):
        if mode == "URL":
            meta = downloader.fetch_info(value)
            thumbnail_url = meta.get("thumbnail")
            cover = downloader.load_thumbnail_image(thumbnail_url) if thumbnail_url else None
            return meta, cover, None
        stamp = media_probe.media_stamp(value)
        info = media_probe.probe_media(value, cancel_check=cancel_check)
        media = media_meta.probe_local(value, kind=info["kind"], duration=info["duration"])
        meta = {**info, "title": media["title"], "platform": info["kind"], "uploader": media["uploader"],
                "media_stamp": stamp}
        return meta, media["cover"], media["size_mb"]

    def _probe_source_worker(self, mode, source, value, request):
        def cancelled():
            return self._probe_closed.is_set() or request != source.request

        if cancelled():
            return
        try:
            metadata = self._read_source(mode, value, cancel_check=cancelled)
        except InterruptedError:
            return
        except Exception as exc:
            self._ui(self._finish_source_probe, mode, source, value, request, None, str(exc))
        else:
            self._ui(self._finish_source_probe, mode, source, value, request, metadata)

    def _finish_source_probe(self, mode, source, value, request, metadata, error=None):
        current = source.value.strip() if mode == "URL" else source.value
        if request != source.request or current != value:
            return
        if mode != "URL" and self._local_files.get(self._path_key(value)) is not source:
            return
        source.loading = False
        if metadata is not None:
            source.meta, source.cover, source.size_mb = metadata
            source.error = None
            if mode == "URL":
                self._network_settings.set_metadata(source.meta)
            else:
                try:
                    same_media = media_probe.media_stamp(value) == source.meta["media_stamp"]
                except OSError:
                    same_media = False
                if not same_media:
                    self._probe_source(mode, source)
                    return
                if source.meta["embedded_subtitles"]:
                    source.media_status = "embedded"
                elif source.meta["has_video"]:
                    self._ocr_probe_queue.put((source, value, request, source.meta["media_stamp"],
                                               source.meta["duration"]))
                    if self._ocr_probe_thread is None:
                        self._ocr_probe_thread = threading.Thread(target=self._load_hard_subtitles, daemon=True)
                        self._ocr_probe_thread.start()
                else:
                    source.media_status = "speech"
        else:
            source.error = "无法读取链接信息。" if mode == "URL" else "无法读取文件信息。"
            if mode == "URL":
                self._network_settings.set_metadata(None)
            else:
                source.media_status = "invalid"
            if error:
                self._log(f"{source.error} {error}")
        if mode == self.mode:
            key = "URL" if mode == "URL" else self._path_key(value)
            if key in self._source_rows:
                self._paint_source_row(key, source)
            if source is self._sources[mode]:
                self._show_source_status()
            self._sync_actions()

    def _load_hard_subtitles(self):
        while not self._probe_closed.is_set():
            args = self._ocr_probe_queue.get()
            if args is None or self._probe_closed.is_set():
                return
            source, path, request, stamp, duration = args
            if request != source.request:
                continue
            try:
                status = media_probe.hard_subtitle_status(
                    path, duration, cancel_check=lambda: self._probe_closed.is_set() or source.request != request,
                )
            except InterruptedError:
                status = "unavailable"
            except Exception:
                status = "unavailable"
            self._ui(self._finish_hard_subtitles, source, path, request, stamp, status)

    def _finish_hard_subtitles(self, source, path, request, stamp, status):
        key = self._path_key(path)
        if self._local_files.get(key) is not source or source.request != request:
            return
        try:
            same_media = media_probe.media_stamp(path) == stamp
        except OSError:
            same_media = False
        if not same_media:
            self._probe_source("Local", source)
            return
        source.meta["ocr_status"] = status
        source.media_status = "hard" if status == "hard" else "speech" if source.meta["has_audio"] else "visual"
        if self.mode == "Local" and key in self._source_rows:
            self._paint_source_row(key, source)

    def _toggle_summary_settings(self):
        self.detail_menu.configure(state="normal" if self.summarize_var.get() else "disabled")

    def _show_course_ai(self, selection):
        if self._course_window is not None:
            self._course_window.set_ai_selection(selection)

    # ---------------- traduccion ----------------
    def _check_translation(self, out_lang):
        """
        Valida que se pueda traducir al destino pedido. Devuelve False para
        abortar el arranque.

        El guard importante es el de turbo: con task='translate' NO falla, chorrea
        texto roto en el idioma original. Sin este aviso el usuario se llevaria
        basura creyendo que tradujo.
        """
        if out_lang is None:
            return True

        if out_lang == "en":
            model = self.model_var.get()
            if not supports_translate(model):
                ok = messagebox.askyesno(
                    APP_TITLE,
                    f"{model} 仅支持转录，直接执行翻译可能得到错误的文本。\n\n"
                    f"是否为本次任务改用 {TRANSLATE_FALLBACK}？")
                if not ok:
                    return False
                self.model_var.set(TRANSLATE_FALLBACK)
            return True

        # Cualquier otro idioma va por la CLI del agente.
        engine = self._ai_choice.engine
        if not summarizer.engine_available(engine):
            messagebox.showwarning(
                APP_TITLE,
                f"翻译为所选语言需要代理 CLI，当前 PATH 中找不到 {engine}。\n\n"
                "Whisper 内置翻译支持英语。")
            return False
        return True

    # ---------------- pipeline ----------------
    def _start(self, do_summary):
        if self.busy:
            return
        mode = self.mode
        if mode == "URL":
            source = self._sources["URL"]
            if not source.value.strip():
                messagebox.showwarning(APP_TITLE, "请先粘贴网络链接。")
                return
            items = [source]
        else:
            items = list(self._local_files.values())
            if not items:
                messagebox.showwarning(APP_TITLE, "请先选择文件。")
                return

        out_lang = OUTPUT_LANGS[self.outlang_var.get()]
        if mode == "URL" and not self._check_translation(out_lang):
            return

        self._close_course()
        if mode == "URL":
            self._course_history_ref = None
        selection = self._ai_choice.selection()
        settings = {
            "model": self.model_var.get(),
            "device": DEVICE_OPTIONS[self.device_var.get()],
            "language": LANGUAGES[self.lang_var.get()],
            "out_lang": out_lang,
            "engine": selection.engine,
            "ai_model": selection.model,
            "detail": DETAILS[self.detail_var.get()],
            "do_summary": do_summary,
        }
        sources = []
        for item in items:
            item.status, item.job_error = "待处理", ""
            value = item.value.strip() if mode == "URL" else item.value
            sources.append(TranscriptionSource(mode, value, item.meta, item.cover))

        self.cancel_flag = False
        self._stream_pending = queue.SimpleQueue()
        self._stream_index = None
        self._pending_progress = None
        if mode == "URL":
            self._clear_transcription()
        self._set_busy(True)
        self._set_stage("正在启动转录…")
        threading.Thread(target=self._pipeline, args=(items, sources, settings), daemon=True).start()

    def _pipeline(self, items, sources, settings):
        completed = 0
        problems = 0

        def collect(index, outcome):
            nonlocal completed, problems
            if outcome.error:
                problems += 1
            elif not outcome.cancelled:
                completed += 1
            self._ui(self._complete_source, items[index], sources[index], settings, outcome)

        def show_device(device):
            self._ui(lambda: self.device_badge.set(
                text=device_label(device), state="ok" if is_gpu(device) else "pend"))

        try:
            process_sources(
                sources, settings, transcriber=self.transcriber, out_dir=self.out_dir,
                read_source=self._read_source, progress_cb=self._progress, log_cb=self._log,
                cancel_check=self._cancelled,
                on_started=lambda index: self._ui(self._begin_source, index, items[index]),
                on_outcome=collect, on_segment=lambda index, text: self._stream_pending.put((index, text)),
                on_device=show_device,
            )
        except Exception:
            problems += 1
            self._log("错误：\n" + traceback.format_exc())
        finally:
            self._ui(self._finish_queue, completed, problems, len(items), self._cancelled())

    def _clear_transcription(self):
        self.result = self.summary_md = self._result_source_ref = self._result_meta = None
        self._chat = []
        self._render_chat()
        self._set_text(self.txt_transcript, "")
        self._set_text(self.txt_summary, "")

    def _begin_source(self, index, item):
        item.status = "处理中"
        already_visible = self.result is not None and self._source_matches_reference(
            self.mode, item, self._result_source_ref, self._result_meta,
        )
        if self._is_viewing_source(item) and not already_visible:
            self._stream_index = index
            self._clear_transcription()
            self._select_result_tab(TAB_TRANSCRIPT)
        self._render_file_list()

    def _is_viewing_source(self, item):
        if self._course_history_ref is not None:
            return self._source_matches_reference(
                self.mode, item, self._course_history_ref, self._result_meta,
            )
        return item is self._sources[self.mode]

    def _show_outcome(self, outcome):
        self.result, self.summary_md = outcome.result, outcome.summary
        self._result_source_ref, self._result_meta = outcome.source_ref, outcome.meta
        self._chat = []
        self._render_chat()
        transcript_view.render_transcript(self.txt_transcript, outcome.result["segments"], self._on_timestamp)
        if outcome.summary:
            mdview.render_markdown(self.txt_summary, outcome.summary)
            self._select_result_tab(TAB_SUMMARY)
        else:
            self._set_text(self.txt_summary, "")
            self._select_result_tab(TAB_TRANSCRIPT)

    def _complete_source(self, item, source, settings, outcome):
        was_streaming = self._stream_index is not None
        self._stream_index = None
        item.job_error = outcome.error or ""
        if outcome.cancelled:
            item.status = "已取消"
        elif outcome.error:
            item.status = "转录已保留" if outcome.result is not None else "失败"
        elif (outcome.result or {}).get("transcript_source") == "embedded_subtitles":
            item.status = "已完成 · 内嵌字幕"
        else:
            item.status = "已完成"

        if source.mode == "URL" and outcome.meta:
            item.request += 1
            item.loading = False
            item.error = None
            item.meta = outcome.meta
            item.cover = outcome.cover
            self._network_settings.set_metadata(outcome.meta)
        if outcome.result is not None:
            if source.mode != "URL":
                outcome.meta = {**(item.meta or {}), **outcome.meta}
                if outcome.cover is None:
                    outcome.cover = item.cover
            item.outcome = outcome
            if outcome.original_segments is not None:
                self._remember_course_original(outcome.source_ref, outcome.original_segments,
                                               outcome.result.get("duration"), outcome.meta)
            try:
                self._save_to_history(source, settings, outcome)
            except (OSError, ValueError) as error:
                item.job_error = " · ".join(part for part in (item.job_error, f"无法保存历史记录：{error}") if part)
                self._log(item.job_error)
            if self._is_viewing_source(item):
                self._show_outcome(outcome)
        elif was_streaming:
            self._set_text(self.txt_transcript, "")
        self._render_file_list()

    def _finish_queue(self, completed, problems, total, cancelled):
        self._pending_progress = None
        self._stream_index = None
        self._set_busy(False)
        if cancelled:
            label, color = "已取消，已完成的结果已保留。", T.PEND
        elif problems:
            label, color = f"处理结束，完成 {completed}/{total}，有问题 {problems}。", T.ERR
        else:
            label, color = f"已完成 {completed}/{total}。" if total > 1 else "已完成", T.OK
        self._set_stage(label, color)

    def _cancelled(self):
        return self.cancel_flag

    def _cancel(self):
        job = self._course_job
        if job is not None:
            if not job.cancelled.is_set():
                job.cancelled.set()
                self._pending_progress = None
                self.btn_cancel.configure(state="disabled")
                self._set_stage("正在取消…", T.PEND, persistent=True)
                if self._course_window is job.window:
                    job.window.set_cancelling()
            return
        self.cancel_flag = True
        self._stage("正在取消…", T.PEND)

    # ---------------- historial ----------------
    def _save_to_history(self, source, settings, outcome):
        meta, result = outcome.meta, outcome.result
        hist_meta = {
            "title": meta.get("title") or "未命名",
            "kind": meta.get("kind") or (meta.get("platform") if source.mode == "URL" else source.mode),
            "platform": meta.get("platform") or source.mode,
            "uploader": meta.get("uploader"),
            "duration": result.get("duration") or meta.get("duration") or 0,
            "source": source.value,
            "source_ref": outcome.source_ref,
            "audio_format_id": meta.get("audio_format_id"),
            "model": outcome.model,
            "transcript_source": result.get("transcript_source"),
            "language": result.get("language") or settings["language"],
            "translated_to": result.get("translated_to"),
            "engine": settings["engine"],
            "engine_model": settings.get("ai_model"),
            "detail": settings["detail"],
        }
        if source.mode == "URL":
            hist_meta["network_source_key"] = network_source_key(meta, source.value)
        else:
            try:
                hist_meta["source_stamp"] = self._original_file_stamp(source.value, meta)
            except (OSError, ValueError):
                pass
        jid = history.save_job(hist_meta, result["segments"], result["text"],
                               outcome.summary, outcome.cover, original_segments=outcome.original_segments)
        self._log(f"已保存到历史记录（{jid}）。")
        if self._sidebar_open:
            self._refresh_history()

    def _refresh_history(self):
        try:
            self.sidebar.refresh()
        except Exception:
            pass

    def _toggle_history(self):
        if self._sidebar_open:
            self._hide_history()
            return
        self.sidebar.refresh()
        self.sidebar.place(relwidth=1, relheight=1)
        self.sidebar.lift()
        self.sidebar.focus_set()
        self.btn_history.configure(fg_color=T.BG_SUBTLE)
        self._sidebar_open = True

    def _hide_history(self, _event=None):
        if self._sidebar_open:
            self.sidebar.place_forget()
            self.btn_history.configure(fg_color="transparent")
            self._sidebar_open = False

    def _dismiss_history_on_click(self, event):
        if not self._sidebar_open:
            return
        widget = event.widget
        while widget is not None:
            if widget in (self.sidebar, self.btn_history):
                return
            widget = getattr(widget, "master", None)
        self._hide_history()

    def _open_history(self, jid):
        if self.busy:
            messagebox.showinfo(APP_TITLE, "请等待当前任务结束。")
            return
        self._cache_opening = None
        data = history.load_job(jid)
        if not data:
            messagebox.showerror(APP_TITLE, "无法加载此历史记录。")
            return
        self._show_history_result(data)

    def _history_deleted(self, job_id):
        self._check_local_caches(
            (key, source) for key, source in self._local_files.items()
            if source.cache is not None and source.cache.history_id == job_id
        )

    def _show_history_result(self, data, *, source_ref=None):
        self._hide_history()
        self._close_course()
        self._course_history_ref = None
        m = data["meta"]
        self._result_meta = m
        self.result = {"text": data["text"], "segments": data["segments"],
                       "language": m.get("language"), "duration": m.get("duration") or 0,
                       "translated_to": m.get("translated_to")}
        self.summary_md = data["summary_md"]

        src = m.get("source")
        ref = m.get("source_ref")
        if source_ref is None:
            if isinstance(ref, (tuple, list)) and len(ref) == 2 and ref[0] in ("url", "video", "audio"):
                source_ref = tuple(ref)
            elif src:
                kind = "url" if str(src).startswith("http") else (
                    "video" if (m.get("kind") or "").lower().startswith("v") else "audio"
                )
                source_ref = kind, src
        self._result_source_ref = source_ref
        self._course_history_ref = self._result_source_ref
        original = data.get("original_segments")
        if original is None and not m.get("translated_to"):
            original = data["segments"]
        if self._course_history_ref and original:
            self._remember_course_original(self._course_history_ref, original, m.get("duration"), m)
        self._sync_actions()

        title = history.display_title(m.get("title"))
        transcript_view.render_transcript(self.txt_transcript, data["segments"], self._on_timestamp)
        self._chat = []
        self._render_chat()
        if data["summary_md"]:
            mdview.render_markdown(self.txt_summary, data["summary_md"])
            self._select_result_tab(TAB_SUMMARY)
        else:
            self._set_text(self.txt_summary, "")
            self._select_result_tab(TAB_TRANSCRIPT)
        self._stage(f"已从历史记录加载：{title[:40]}", T.OK)

    def _set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.btn_transcribe.configure(state=state)
        self.btn_full.configure(state=state, text="正在处理…" if busy else "转录并生成摘要")
        self.input_btn.configure(state=state)
        self.input_entry.configure(state="readonly" if busy or self.mode == "Local" else "normal")
        self._network_settings.set_enabled(not busy)
        self._ai_choice.set_enabled(not busy)
        self.mode_seg.configure(state=state)
        if busy:
            self._cache_opening = None
            self._set_stage("")
            self.progress.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 0))
            self.btn_course.configure(state="disabled")
            self.btn_full.grid_forget()
            self.btn_cancel.configure(state="normal")
            self.btn_cancel.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        else:
            self._pending_progress = None
            self.btn_cancel.grid_forget()
            self.btn_full.grid(row=0, column=1, sticky="ew", padx=(6, 0))
            self._sync_actions()
            if self._prog_mode == "indeterminate":
                self._prog_mode = "determinate"
                self.progress.stop()
                self.progress.configure(mode="determinate")
            self.progress.grid_forget()
            self.progress.set(0)
            self.progress_txt.configure(text="")
        self._render_file_list()

    # ---------------- buscador ----------------
    def _select_result_tab(self, tab):
        self.tabs.set(tab)
        self._schedule_search(reveal=True)

    def _searching_tab(self, tab):
        return tab == self.tabs.get() and bool(self.search_entry.get().strip())

    def _search_document_changed(self, tab):
        if (self.search_entry.get().strip()
                and (tab == self.tabs.get() or self.search_scope.get() == SEARCH_ALL_TABS)):
            self._schedule_search()

    def _schedule_search(self, *, reveal=False):
        self._search_reveal = self._search_reveal or reveal
        if self._search_job is None:
            self._search_job = self.after(100, self._refresh_search)

    def _refresh_search(self, *, step=0):
        if self._search_job is not None:
            self.after_cancel(self._search_job)
            self._search_job = None
        reveal, self._search_reveal = self._search_reveal, False
        current = self.tabs.get()
        query = self.search_entry.get().strip()
        all_tabs = self.search_scope.get() == SEARCH_ALL_TABS
        for tab, controller in self._search.items():
            active = tab == current
            if not query or (not active and not all_tabs):
                if controller.query:
                    controller.clear()
                continue
            continuing = controller.query == query and bool(controller.matches)
            if controller.needs_refresh(query):
                controller.search(query, preserve=True, reveal=False,
                                  backwards=active and step < 0 and not continuing)
            if active and (step or reveal):
                if step < 0 and continuing:
                    controller.prev()
                elif step > 0 and continuing:
                    controller.next()
                else:
                    controller.reveal_current()

        active_search = self._search[current]
        matches = len(active_search.matches)
        status = f"{active_search.current()}/{matches}" if query else ""
        if query and all_tabs:
            total = sum(len(controller.matches) for controller in self._search.values())
            status = f"{status} · 共 {total} 处"
        self.search_count.configure(text=status)
        self.search_next_btn.configure(state="normal" if matches else "disabled")

    def _search_next(self):
        self._refresh_search(step=1)
        return "break"

    def _search_prev(self):
        self._refresh_search(step=-1)
        return "break"

    # ---------------- chat / Q&A ----------------
    def _render_chat(self):
        if not self._chat:
            self._set_text(self.txt_chat,
                           "可以根据转录内容提问，并通过回答里的 [mm:ss] 回看对应片段。"
                           "\n\n请先完成转录，或打开一条历史记录。")
            return
        md = ""
        for role, text in self._chat:
            if role == "q":
                md += f"**你的问题：** {text}\n\n"
            elif role == "a":
                md += f"{text}\n\n---\n\n"
            else:  # pensando
                md += f"_{text}_\n\n"
        mdview.render_markdown(self.txt_chat, md)
        if not self._searching_tab(TAB_CHAT):
            self.txt_chat._textbox.see("end")

    def _chat_send(self):
        if self._chat_busy or self._course_job is not None:
            return
        q = self.chat_entry.get().strip()
        if not q:
            return
        if not self.result or not self.result.get("segments"):
            messagebox.showinfo(APP_TITLE, "请先完成转录，或打开一条历史记录，再提问。")
            return
        self.chat_entry.delete(0, "end")
        self._chat.append(("q", q))
        self._chat.append(("t", "正在生成回答…"))
        self._render_chat()
        self._chat_busy = True
        self.chat_send_btn.configure(state="disabled", text="回答中…")
        selection = self._ai_choice.selection()
        threading.Thread(target=self._chat_worker, args=(q, selection, self.result), daemon=True).start()

    def _chat_worker(self, question, selection, result):
        try:
            ts = "\n".join(
                f"[{transcript_view._fmt_ts(s.get('start', 0))}] {s.get('text', '')}"
                for s in result["segments"])
            prompt = _QA_PROMPT.format(transcript=ts, question=question)
            ans = summarizer.run_cli(selection.engine, prompt, timeout=300, model=selection.model)
        except Exception as e:
            ans = f"_无法从 {selection.label} 获取回答。{e}_"

        def finish():
            self._chat_busy = False
            self.chat_send_btn.configure(state="normal", text="提问")
            if self.result is not result:
                return
            if self._chat and self._chat[-1][0] == "t":
                self._chat.pop()
            self._chat.append(("a", (ans or "").strip() or "_暂无回答_"))
            self._render_chat()
        self._ui(finish)

    # ---------------- ver el momento (timestamp click) ----------------
    def _on_timestamp(self, seconds):
        ref = self._result_source_ref
        secs = max(0.0, float(seconds or 0))
        ts = transcript_view._fmt_ts(secs)
        if not ref:
            self._stage("找不到关联的音视频来源，无法跳转。", T.PEND)
            return
        kind, target = ref
        if kind == "url":
            try:
                address = urlsplit(target)
                query = [(key, value) for key, value in parse_qsl(address.query, keep_blank_values=True) if key != "t"]
                query.append(("t", str(int(secs))))
                webbrowser.open(address._replace(query=urlencode(query)).geturl())
                self._stage(f"正在打开视频并跳转到 {ts}…", T.OK)
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"无法打开浏览器。\n{e}")
        elif kind == "video":
            if not (target and os.path.exists(target)):
                messagebox.showwarning(APP_TITLE, "原路径中的视频文件已不存在。")
                return
            if (self._course_window is not None and self._course_timeline is not None
                    and self._same_source(self._course_timeline["source"], target)):
                self._course_window.lift()
                self._course_window.seek(secs)
                return
            self._show_video_moment(target, secs)
        else:  # audio
            if (self._course_window is not None and self._course_timeline is not None
                    and self._same_source(self._course_timeline["source"], target)):
                self._course_window.lift()
                self._course_window.seek(secs)
                return
            if target and os.path.exists(target):
                try:
                    open_path(target)
                    self._stage(f"正在打开音频（对应时间 {ts}）…", T.OK)
                except Exception as e:
                    messagebox.showerror(APP_TITLE, f"无法打开音频。\n{e}")
            else:
                self._stage("原路径中的音频文件已不存在。", T.PEND)

    def _show_video_moment(self, path, seconds):
        win = ctk.CTkToplevel(self)
        win.title(f"视频预览 · {transcript_view._fmt_ts(seconds)}")
        win.configure(fg_color=T.BG)
        win.geometry("760x540")
        win.transient(self)
        state = {"sec": max(0.0, float(seconds)), "img": None}

        img_label = ctk.CTkLabel(win, text="正在读取视频画面…", fg_color=T.MUTED, font=T.settings_font(),
                                 corner_radius=8, text_color=T.FG_MUTED)
        img_label.pack(padx=16, pady=(16, 8), fill="both", expand=True)
        time_label = ctk.CTkLabel(win, text="", font=T.mono(15, "bold"), text_color=T.TEXT)
        time_label.pack(pady=(0, 2))
        txt_label = ctk.CTkLabel(win, text="", font=T.settings_font(), text_color=T.FG_MUTED,
                                 wraplength=700, justify="left")
        txt_label.pack(padx=16, pady=(0, 8), fill="x")

        def fit_caption(event):
            if event.widget == win:
                width = event.width / txt_label._get_widget_scaling()
                txt_label.configure(wraplength=max(1, width - 32))

        win.bind("<Configure>", fit_caption, add="+")
        ctrl = ctk.CTkFrame(win, fg_color="transparent")
        ctrl.pack(pady=(0, 14))

        def seg_text_at(sec):
            best = ""
            for s in (self.result.get("segments") if self.result else []):
                if s.get("start", 0) <= sec < s.get("end", 0):
                    best = s.get("text", "")
                elif s.get("start", 0) > sec:
                    break
            return best

        def refresh():
            sec = state["sec"]
            time_label.configure(text=transcript_view._fmt_ts(sec))
            txt_label.configure(text=seg_text_at(sec))
            img = media_meta.frame_at(path, sec)
            if img is not None:
                w = 700
                h = int(img.height * (w / img.width))
                if h > 380:
                    h = 380
                    w = int(img.width * (h / img.height))
                cimg = ctk.CTkImage(light_image=img, dark_image=img, size=(w, h))
                state["img"] = cimg
                img_label.configure(image=cimg, text="")
            else:
                img_label.configure(text="暂无可用画面", image=None)

        def step(d):
            state["sec"] = max(0, state["sec"] + d)
            refresh()

        ghost_button(ctrl, "后退 5 秒", lambda: step(-5), height=32, width=80,
                     font=T.settings_font()).pack(side="left", padx=6)
        ghost_button(ctrl, "前进 5 秒", lambda: step(5), height=32, width=80,
                     font=T.settings_font()).pack(side="left", padx=6)
        primary_button(ctrl, "在播放器中打开", lambda: open_path(path),
                       height=32, width=170, font=T.font(13, "bold")).pack(side="left", padx=6)

        refresh()
        win.after(60, win.lift)

    # ---------------- AI 笔记生成器 ----------------
    @staticmethod
    def _path_key(path):
        return os.path.normcase(os.path.realpath(path))

    def _same_source(self, first, second):
        return self._path_key(first) == self._path_key(second)

    @staticmethod
    def _original_file_stamp(path, metadata):
        known = metadata.get("media_stamp")
        if known:
            return {"path": os.path.normcase(known[0]), "size": known[1], "mtime_ns": known[2]}
        return course_input.source_identity(path)

    def _course_source(self):
        if self._course_history_ref:
            kind, value = self._course_history_ref
            if kind == "url" or os.path.isfile(value):
                return self._course_history_ref
            return None
        source = self._sources[self.mode]
        if self.mode == "URL":
            value = source.value.strip()
            try:
                parsed = urlsplit(value)
            except ValueError:
                return None
            if parsed.scheme in ("http", "https") and parsed.hostname:
                return "url", value
            return None
        kind = (source.meta or {}).get("kind")
        if kind and not source.error and os.path.isfile(source.value):
            return kind.lower(), source.value
        return None

    def _remember_course_original(self, ref, segments, duration, metadata):
        if not segments:
            return
        kind, value = ref
        if kind == "url":
            source = metadata.get("network_source_key") or network_source_key(metadata, value)
            key = (kind, source, metadata.get("audio_format_id"))
            stamp = source
        else:
            try:
                stamp = course_input.source_identity(value)
            except (OSError, ValueError):
                return
            expected = metadata.get("source_stamp")
            if expected is None and metadata.get("media_stamp"):
                expected = self._original_file_stamp(value, metadata)
            if expected is not None and expected != stamp:
                return
            key = (kind, stamp["path"], None)
        self._course_originals[key] = stamp, [dict(cue) for cue in segments], duration

    def _open_course(self):
        if self.busy or self._chat_busy:
            return
        ref = self._course_source()
        if not ref:
            return
        self._cache_opening = None
        if self._course_window is not None:
            self._course_window.lift()
            self._course_window.focus_set()
            return
        from core.course.timeline import load_cached_timeline
        from ui.course_window import CourseWindow

        kind, value = ref
        meta = dict((self._result_meta if self._course_history_ref else self._sources[self.mode].meta) or {})
        cached = None
        try:
            if kind == "url":
                key = meta.get("network_source_key") or network_source_key(meta, value)
                directory = course_input.network_course_directory(self.out_dir, key)
            else:
                directory = course_input.course_directory(self.out_dir, value)
                cached = load_cached_timeline(value, directory)
        except (OSError, ValueError) as exc:
            messagebox.showerror("AI 笔记生成器", str(exc), parent=self)
            return
        self._course_ref, self._course_metadata = ref, meta
        self._course_window = CourseWindow(
            self, meta.get("title") or (value if kind == "url" else Path(value).name),
            directory, on_prepare=self._prepare_course,
            on_generate=self._generate_course, on_cancel=self._cancel, on_close=self._close_course,
            project_root=PROJECT_ROOT, on_style_draft=self._draft_course_style,
            on_restyle=self._restyle_course, on_redraw=self._redraw_course_diagram,
            ai_selection=self._ai_choice.selection(),
        )
        if cached:
            segments = [{k: cue[k] for k in ("start", "end", "text")} for cue in cached["segments"]]
            self._show_prepared_course(self._course_window, cached, segments,
                                       (course_input.source_identity(value),), directory, meta)

    def _close_course(self):
        window = self._course_window
        if window is not None:
            if self._course_job is not None and self._course_job.window is window:
                self._cancel()
            self._course_window = None
            self._course_timeline = None
            self._course_ref, self._course_metadata, self._course_assets = None, None, ()
            window.destroy()

    def _prepare_course(self):
        from core.course.timeline import prepare_course, prepare_text_course

        window, ref = self._course_window, self._course_ref
        if window is None or ref is None or self.busy or self._chat_busy:
            return
        kind, value = ref
        metadata = dict(self._course_metadata or {})
        download_settings = self._network_settings.settings()
        if kind == "url" and self._course_history_ref:
            current = self._sources["URL"]
            history_key = metadata.get("network_source_key") or network_source_key(metadata, value)
            if network_source_key(current.meta, current.value.strip()) != history_key:
                download_settings = replace(download_settings, audio_track=None)
        originals = dict(self._course_originals)
        model, device = self.model_var.get(), DEVICE_OPTIONS[self.device_var.get()]
        language = LANGUAGES[self.lang_var.get()]

        def work(report, cancelled):
            meta = metadata
            source_ref = ref
            warnings = ()
            media = None
            if kind == "url":
                if not meta.get("raw"):
                    report(None, "正在查询链接的下载规格…")
                    meta = downloader.fetch_info(value)
                media = prepare_network_media(value, meta, download_settings, Path(self.out_dir) / "downloads",
                                              progress_cb=report, cancel_check=cancelled)
                source_ref = (kind, meta.get("webpage_url") or value)
                directory = course_input.network_course_directory(self.out_dir, media.source_key)
                video_path, audio_path = media.video_path, media.audio_path
                warnings = media.warnings
                for warning in warnings:
                    self._log(warning)
                if media.resolution:
                    self._log(f"笔记视频素材：{media.resolution}p {media.codec or ''}".rstrip())
                primary_path = video_path or audio_path
                if primary_path is None:
                    raise ValueError("该链接没有可用的音视频素材。")
                assets = tuple(course_input.source_identity(path) for path in dict.fromkeys(
                    path for path in (video_path, audio_path) if path is not None))
                source_stamp = {"network": media.source_key, "video_id": media.video_id,
                                "audio_id": media.audio_id, "assets": list(assets)}
                transcript_asset = course_input.source_identity(audio_path or primary_path)
                transcript_stamp = {"network": media.source_key, "audio_id": media.audio_id,
                                    "asset": transcript_asset}
                audio_hash = sha256(str(media.audio_id or media.video_id or "visual").encode()).hexdigest()[:16]
                subtitle_dir = directory / "transcripts" / audio_hash
                original = (originals.get((kind, media.source_key, media.audio_id)) if media.audio_id else None)
                if original is None and media.audio_id and not download_settings.audio_track:
                    original = originals.get((kind, media.source_key, None))
                info = media_probe.probe_media(primary_path, cancel_check=cancelled, inspect_subtitles=False)
            else:
                primary_path = Path(value)
                asset = course_input.source_identity(primary_path)
                assets = (asset,)
                info = media_probe.probe_media(primary_path, cancel_check=cancelled, inspect_subtitles=False)
                source_ref = (info["kind"].lower(), value)
                video_path = primary_path if info["has_video"] else None
                audio_path = primary_path if info["has_audio"] else None
                directory = subtitle_dir = course_input.course_directory(self.out_dir, value)
                source_stamp = None
                transcript_stamp = asset
                original = originals.get((source_ref[0], asset["path"], None))

            duration = info["duration"]
            stage = ["证据已准备"]
            cached_segments = course_input.load_subtitles(subtitle_dir, transcript_stamp, duration)
            segments = cached_segments
            if not segments and original and (kind == "url" or original[0] == transcript_stamp):
                try:
                    segments = course_input.validate_segments(original[1], duration)
                except ValueError:
                    segments = None
            if segments:
                stage.append("已复用同源字幕")
            if not segments:
                report(None, "正在检查内嵌字幕…")
                caption_paths = tuple(dict.fromkeys(path for path in (video_path, audio_path) if path))
                if kind == "url" and download_settings.audio_track:
                    caption_paths = (audio_path,) if audio_path and audio_path != video_path else ()
                for path in caption_paths:
                    segments = course_input.read_embedded_subtitles(path, duration, cancel_check=cancelled)
                    if segments:
                        stage.append(f"已读取 {len(segments)} 条内嵌字幕")
                        self._log(stage[-1])
                        break
            if not segments and audio_path:
                segments = self._transcribe_course(audio_path, model, device, report, language=language,
                                                   cancel_check=cancelled)
            if cancelled():
                raise InterruptedError()
            self._check_note_assets(assets)
            segments = course_input.validate_segments(segments) if segments else []
            if (audio_path is not None and video_path and audio_path != video_path and segments and duration
                    and max(cue["end"] for cue in segments) > duration + 2):
                warnings = (*warnings, "音视频时间轴不一致，已改用文字证据。")
                self._log(warnings[-1])
                video_path = None
            directory.mkdir(parents=True, exist_ok=True)
            staging = TemporaryDirectory(prefix=".prepare-", dir=directory, ignore_cleanup_errors=True)
            stage_dir = Path(staging.name)
            try:
                if segments and (not cached_segments or not (subtitle_dir / "transcript.srt").is_file()):
                    course_input.save_subtitles(stage_dir / "subtitles", transcript_stamp, segments)
                options = dict(source_stamp=source_stamp, source_ref=source_ref, title=meta.get("title"),
                               progress_cb=report, cancel_check=cancelled, staging_dir=stage_dir)
                if video_path:
                    timeline = prepare_course(video_path, segments, directory, **options)
                else:
                    timeline = prepare_text_course(audio_path or primary_path, segments, directory,
                                                   duration=duration, **options)
            except Exception:
                staging.cleanup()
                raise
            resolved = (download_settings, media) if media else None
            return _PreparedCourse(staging, subtitle_dir, timeline, segments, assets, directory, meta,
                                   " · ".join([*stage, *warnings]), resolved)

        self._start_course_job(window, "prepare", work)

    @staticmethod
    def _check_note_assets(assets):
        for stamp in assets:
            if course_input.source_identity(stamp["path"]) != stamp:
                raise ValueError("来源文件已变化，请重新准备证据。")

    def _transcribe_course(self, path, model, device, report, *, language=None, cancel_check):
        report(None, "正在加载转录模型…")
        active_device = self.transcriber.load(model, device, log_cb=self._log)

        def transcribe():
            if cancel_check():
                raise InterruptedError()
            return self.transcriber.transcribe(
                str(path), language=language, cancel_check=cancel_check, log_cb=self._log,
                progress_cb=lambda fraction, _label: report(fraction, "正在转录语音…"),
            )["segments"]

        try:
            return transcribe()
        except RuntimeError as exc:
            device_error = any(word in str(exc).lower() for word in ("cuda", "cublas", "cudnn", "out of memory"))
            if active_device != "cuda" or not device_error or cancel_check():
                raise
            self._log(f"CUDA: {exc}")
            report(None, "CUDA 转录失败，改用 CPU…")
            self.transcriber = Transcriber()
            self.transcriber.load(model, "cpu", log_cb=self._log)
            return transcribe()

    def _generate_course(self, selected_frames, ai_selection, style_id=None, layout="reading", diagram_type="tree",
                         *, reuse_result=None):
        from core.course.notes import generate_course_notes
        from core.course.styles import DEFAULT_STYLE_ID, load_style

        window, timeline = self._course_window, self._course_timeline
        if window is None or timeline is None or self.busy or self._chat_busy:
            return
        try:
            directory = window.output_dir
            self._check_note_assets(self._course_assets)
            style = load_style(PROJECT_ROOT, style_id or DEFAULT_STYLE_ID)
        except (OSError, ValueError) as exc:
            window.set_error(str(exc))
            return
        if reuse_result is not None and (reuse_result.get("course_id") != timeline["course_id"]
                                        or reuse_result.get("timeline_cache_key") != timeline["cache_key"]):
            window.set_error("请打开与已保存笔记对应的证据。")
            return
        selected = dict(selected_frames)

        def work(report, cancelled):
            options = dict(engine=ai_selection.engine, model=ai_selection.model or "",
                           style=style, layout=layout, diagram_type=diagram_type,
                           progress_cb=report, cancel_check=cancelled)
            if reuse_result is None:
                result = generate_course_notes(timeline, directory, selected, **options)
            else:
                from core.course.notes import regenerate_course_genre

                result = regenerate_course_genre(reuse_result, **options)
            return result, selected

        self._start_course_job(window, "generate", work)

    def _draft_course_style(self, request, mode, base_id, ai_selection):
        from core.course.styles import draft_style

        window = self._course_window
        if window is None:
            return
        if self.busy or self._chat_busy:
            window.set_style_error("当前任务结束后即可起草体裁风格。")
            return

        def work(_report, cancelled):
            return draft_style(
                PROJECT_ROOT, request, mode=mode, base_id=base_id,
                engine=ai_selection.engine, model=ai_selection.model or "",
                cancel_check=cancelled,
            )

        self._start_course_job(window, "style", work)

    def _restyle_course(self, result, layout):
        from core.course.notes import restyle_course_notes

        window = self._course_window
        if window is None or self.busy or self._chat_busy:
            return

        def work(report, cancelled):
            return restyle_course_notes(result, layout=layout, progress_cb=report,
                                        cancel_check=cancelled)

        self._start_course_job(window, "restyle", work)

    def _redraw_course_diagram(self, result, diagram_type, ai_selection, layout):
        from core.course.notes import regenerate_course_diagram

        window, timeline = self._course_window, self._course_timeline
        if window is None or timeline is None or self.busy or self._chat_busy:
            return
        if (result.get("course_id") != timeline["course_id"]
                or result.get("timeline_cache_key") not in (None, timeline.get("cache_key"))):
            window.set_error("请打开与已保存笔记对应的证据。")
            return

        def work(report, cancelled):
            self._check_note_assets(self._course_assets)
            return regenerate_course_diagram(
                result, diagram_type=diagram_type, layout=layout,
                engine=ai_selection.engine, model=ai_selection.model or "",
                progress_cb=report, cancel_check=cancelled,
            )

        self._start_course_job(window, "redraw", work)

    def _start_course_job(self, window, action, work):
        job = _CourseJob(window, action, threading.Event())
        self._course_job = job
        self._pending_progress = None
        self._set_busy(True)
        self.btn_full.configure(text="正在处理笔记…")
        label = {"prepare": "正在准备证据…", "generate": "正在生成 AI 笔记…",
                 "style": "正在起草体裁风格…", "restyle": "正在本地重新排版…",
                 "redraw": "正在用已保存的讲述单元更新导图…"}[action]
        window.set_busy(True, label)
        self._progress(None, label)

        last_progress = 0.0
        last_label = None

        def report(fraction, message):
            nonlocal last_progress, last_label
            if job.cancelled.is_set():
                return
            now = time.monotonic()
            if message != last_label or now - last_progress >= 0.15:
                last_progress, last_label = now, message
                self._ui(self._show_course_progress, job, fraction, message)

        def run():
            result, error = None, None
            try:
                result = work(report, job.cancelled.is_set)
            except Exception as exc:
                if not job.cancelled.is_set() and not isinstance(exc, InterruptedError):
                    error = str(exc)
                    self._log(traceback.format_exc())
            self._ui(self._finish_course_job, job, result, error)

        threading.Thread(target=run, daemon=True).start()

    def _show_course_progress(self, job, fraction, message):
        if self._course_job is job and self._course_window is job.window and not job.cancelled.is_set():
            self._apply_progress(fraction, message)
            job.window.set_busy(True, message, fraction)

    def _finish_course_job(self, job, result, error):
        current = self._course_job is job
        window, action = job.window, job.action
        cancelled = job.cancelled.is_set() or self._course_window is not window or self._close_after_course
        if action == "prepare" and result is not None:
            from core.course.timeline import publish_timeline_stage

            try:
                if current and not cancelled:
                    self._check_note_assets(result.assets)
                    publish_timeline_stage(result.staging.name, result.directory,
                                           subtitle_directory=result.subtitle_directory)
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)
                self._log(traceback.format_exc())
            finally:
                result.staging.cleanup()
        if not current:
            return
        if cancelled:
            result = error = None
        self._course_job = None
        self._set_busy(False)
        if self._close_after_course:
            self.destroy()
            return
        status = {"prepare": "证据已就绪", "generate": "笔记已生成",
                  "style": "体裁风格草稿已就绪", "restyle": "笔记已重新排版",
                  "redraw": "导图已更新"}[action]
        if error or result is None:
            status = "笔记任务失败" if error else "笔记任务已取消"
        color = T.ERR if error else (T.PEND if result is None else T.OK)
        self._set_stage(f"{status}：{error}" if error else status, color)
        if self._course_window is not window:
            return
        window.set_busy(False, status)
        if action == "style":
            if result is None:
                window.set_style_error(error or "体裁风格起草已取消。")
            else:
                window.set_style_draft(result)
        elif error:
            window.set_error(error)
        elif result is not None and action == "prepare":
            self._show_prepared_course(window, result.timeline, result.segments, result.assets,
                                       result.directory, result.metadata, result.status, result.resolved)
        elif result is not None and action == "generate":
            note_result, selection = result
            window.set_result(note_result, selection=selection)
        elif result is not None:
            window.set_result(result, action=action)

    def _show_prepared_course(self, window, timeline, segments, assets, directory, meta, stage="证据已准备",
                              resolved=None):
        from core.course.notes import load_latest_course_result

        reused = self._course_timeline == timeline and window.output_dir == directory
        self._course_timeline = timeline
        self._course_assets = assets
        self._course_metadata = meta
        window.output_dir = directory
        current = self.result and self.result.get("segments")
        source = tuple(timeline.get("source_ref") or ("video", timeline["source"]))
        if resolved and self.mode == "URL":
            current_link = self._sources["URL"]
            actual_key = resolved[1].source_key
            selected_key = network_source_key(current_link.meta, current_link.value.strip())
            if selected_key == actual_key or self._course_ref == ("url", current_link.value.strip()):
                current_link.meta = meta
                self._network_settings.set_metadata(meta)
                self._network_settings.set_resolved_media(*resolved)
        if reused:
            window.set_busy(False, stage)
            return
        same_transcript = (self._result_source_ref == source and current == segments
                           and not self.result.get("translated_to"))
        if not segments:
            self._clear_transcription()
            self._select_result_tab(TAB_TRANSCRIPT)
        elif not same_transcript:
            self._show_course_transcript(source, segments, timeline["duration"], timeline.get("title"), meta)
        video_path = timeline["source"] if timeline.get("media_kind", "video") == "video" else None
        window.set_timeline(timeline, video_path=video_path, stage=stage)
        previous = load_latest_course_result(directory, course_id=timeline["course_id"])
        if previous is not None and previous.get("timeline_cache_key") in (None, timeline["cache_key"]):
            window.set_result(previous, restore_choices=True)
        if source[0] != "url":
            key = self._path_key(source[1])
            item = self._local_files.get(key)
            if item is not None and (item.cache is None or not item.cache.has_evidence):
                self._check_local_caches(((key, item),))

    def _show_course_transcript(self, source, segments, duration, title, meta):
        kind = source[0].capitalize() if source[0] != "url" else "URL"
        self._result_meta = {
            **meta, "title": title or Path(source[1]).name,
            "platform": meta.get("platform") or kind, "kind": kind,
            "duration": duration,
        }
        self._result_source_ref = source
        self.result = {"segments": segments, "text": "\n".join(cue["text"] for cue in segments),
                       "duration": duration}
        self.summary_md = None
        self._set_text(self.txt_summary, "")
        self._chat = []
        self._render_chat()
        transcript_view.render_transcript(self.txt_transcript, segments, self._on_timestamp)

    # ---------------- exportar ----------------
    def _export(self, kind):
        try:
            if kind in ("txt", "srt") and not self.result:
                return self._warn_empty("转录内容")
            if kind in ("md", "pdf") and not self.summary_md:
                return self._warn_empty("摘要")

            path = self._ask_save(kind)
            if not path:
                return

            if kind == "txt":
                exporters.save_txt(path, self.result["text"])
            elif kind == "srt":
                exporters.save_srt(path, self.result["segments"])
            elif kind == "md":
                exporters.save_md(path, self.summary_md, self._result_meta)
            elif kind == "pdf":
                exporters.save_pdf(path, self.summary_md, self._result_meta)

            self._stage(f"已保存：{os.path.basename(path)}", T.OK)
        except Exception as e:
            messagebox.showerror(APP_TITLE, f"无法保存文件。\n{e}")

    # ---------------- paquete de video (para editar con un agente) ----------
    def _export_video_package(self):
        """
        Exporta transcripcion + indice por palabra + frames a una carpeta.

        Necesita tiempos por palabra, que la transcripcion normal no calcula:
        si el resultado actual no los tiene, se rehace la pasada de STT (en
        Metal/CUDA son segundos) en vez de exportar un paquete a medias.
        """
        if self.busy:
            return
        ref = self._result_source_ref
        if not ref or ref[0] == "url":
            messagebox.showinfo(
                APP_TITLE,
                "生成视频包需要本地文件。\n\n"
                "如果当前来源是网络链接，请先下载视频，再通过「视频」打开本地文件。")
            return
        path = ref[1]
        if not (path and os.path.exists(path)):
            messagebox.showwarning(APP_TITLE, "原路径中的文件已不存在。")
            return
        if not self.result or not self.result.get("segments"):
            return self._warn_empty("转录内容")

        cfg = {
            "path": path,
            "result": self.result,
            "model": self.model_var.get(),
            "device": DEVICE_OPTIONS[self.device_var.get()],
            "language": LANGUAGES[self.lang_var.get()],
            "title": (self._result_meta or {}).get("title") or os.path.basename(path),
        }
        self.cancel_flag = False
        self._set_busy(True)
        self._select_result_tab(TAB_LOG)
        threading.Thread(target=self._video_package_worker, args=(cfg,), daemon=True).start()

    def _video_package_worker(self, cfg):
        status, color = "已取消", T.PEND
        try:
            result = cfg["result"]
            if not result.get("words"):
                self._log("当前转录缺少逐词时间戳，正在重新转录并生成逐词索引。")
                self._stage("正在对齐逐词时间戳…")
                self._progress(0.0)
                self.transcriber.load(cfg["model"], cfg["device"],
                                      log_cb=self._log, word_timestamps=True)
                result = self.transcriber.transcribe(
                    cfg["path"], language=cfg["language"], word_timestamps=True,
                    progress_cb=lambda f, s: self._progress(f, s),
                    cancel_check=self._cancelled, log_cb=self._log)
                if self._cancelled():
                    return
                self.result = result
                segs = result["segments"]
                self._enqueue(lambda: transcript_view.render_transcript(
                    self.txt_transcript, segs, self._on_timestamp))

            self._stage("正在生成视频包…")
            self._progress(None)
            pkg = video_index.build_package(
                cfg["path"], result, self.out_dir, title=cfg["title"],
                meta={"model": cfg["model"]}, log_cb=self._log)

            status, color = "视频包已生成", T.OK
            self._ui(messagebox.showinfo, APP_TITLE,
                     f"视频包保存在以下位置：\n{pkg}\n\n可用 Claude Code 打开此目录。"
                     "目录中的 README 说明了文件格式及如何渲染剪辑。")
            self._ui(lambda: open_path(pkg))
        except Exception as e:
            if self._cancelled():
                self._log("用户取消了任务。")
            else:
                self._log("错误：\n" + traceback.format_exc())
                status, color = "生成视频包失败", T.ERR
                self._ui(messagebox.showerror, APP_TITLE, f"无法生成视频包。\n{e}")
        finally:
            self._ui(self._set_busy, False)
            self._stage(status, color)

    # ---------------- lote de videos ----------------
    def _ask_save(self, ext):
        return filedialog.asksaveasfilename(
            title="保存文件", defaultextension=f".{ext}",
            initialfile=exporters.default_filename((self._result_meta or {}).get("title"), ext),
            initialdir=self.out_dir, filetypes=[(ext.upper(), f"*.{ext}"), ("所有文件", "*.*")])

    def _warn_empty(self, what):
        messagebox.showinfo(APP_TITLE, f"暂无可用的{what}。")

    def _copy_active(self):
        tab = self.tabs.get()
        if tab == TAB_SUMMARY and self.summary_md:
            text = self.summary_md          # copiar el Markdown crudo, no el render
        else:
            tb = {TAB_TRANSCRIPT: self.txt_transcript, TAB_SUMMARY: self.txt_summary,
                  TAB_LOG: self.txt_log}.get(tab, self.txt_transcript)
            text = tb.get("1.0", "end").strip()
        if not text:
            return self._warn_empty("内容")
        self.clipboard_clear()
        self.clipboard_append(text)
        self._stage("已复制到剪贴板", T.OK)

    def _open_out_dir(self):
        open_path(self.out_dir)

    # ---------------- misc ----------------
    def _autopaste_url(self):
        try:
            clip = self.clipboard_get()
            if clip and ("youtube.com/" in clip or "youtu.be/" in clip or clip.startswith("http")):
                if self.mode == "URL" and not self._sources["URL"].value:
                    self.input_entry.set(clip.strip())
        except Exception:
            pass

    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(APP_TITLE, "任务正在运行。确定退出吗？"):
                return
            if self._course_job is not None:
                self._close_after_course = True
                self._cancel()
                return
            self.cancel_flag = True
        self.destroy()

    def destroy(self):
        for job in (self._search_job, self._status_hide_job):
            if job is not None:
                self.after_cancel(job)
        self._probe_closed.set()
        self._probe_queue.put(None)
        self._ocr_probe_queue.put(None)
        self._cache_queue.put(None)
        super().destroy()


if __name__ == "__main__":
    app = TranscriberApp()
    app.mainloop()
