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

import customtkinter as ctk
from tkinter import filedialog, messagebox

from ui import theme as T
from ui.widgets import (PreviewCard, StatusChip, SectionTitle,
                        primary_button, ghost_button, danger_button, option_menu, source_label)
from ui.skeleton import SkeletonPreview
from ui.history_panel import HistoryPanel
from ui.terminal import TerminalPanel
from ui import mdview
from ui import transcript_view
from core import downloader, exporters, media_meta, history, video_index, video_batch
from core.transcriber import (Transcriber, AVAILABLE_MODELS, DEFAULT_MODEL,
                              DEVICE_CHOICES, GPU_LABEL, BACKEND_NAME,
                              TRANSLATE_FALLBACK, gpu_available, device_label,
                              is_gpu, supports_translate)
from core import summarizer, translator
from core.course import input as course_input

APP_TITLE = "音视频转录"
PROJECT_ROOT = Path(__file__).resolve().parent
AUDIO_EXTS = [("音频文件", "*.mp3 *.wav *.m4a *.flac *.ogg *.opus *.aac *.wma"), ("所有文件", "*.*")]
VIDEO_EXTS = [("视频文件", "*.mp4 *.mkv *.mov *.avi *.webm *.flv *.wmv *.m4v"), ("所有文件", "*.*")]

SOURCE_LABELS = {"Audio": "音频", "Video": "视频", "URL": "网络链接"}
TAB_TRANSCRIPT, TAB_SUMMARY, TAB_CHAT, TAB_LOG = "转录", "摘要", "问答", "日志"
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
        self.mode = "URL"
        self.source_path = None       # archivo local
        self.fetched_url = None       # ultima URL con preview cargado
        self.meta = None              # dict de fetch_info
        self.transcriber = Transcriber()
        self.result = None            # dict de transcripcion
        self.summary_md = None
        self.busy = False
        self.cancel_flag = False
        self._prog_mode = "determinate"
        self._current_cover = None     # PIL.Image de la caratula/thumbnail actual (para historial)
        self._sidebar_open = False
        self._source_ref = None        # ("url"|"video"|"audio", ruta_o_url) para "ver el momento"
        self._result_source_ref = None
        self._course_window = None
        self._course_timeline = None
        self._course_original = None
        self._course_history_video = None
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
        self._stream_pending = []      # fragmentos de transcripcion en vivo
        self._pending_progress = None  # ultima (fraccion, status)

        self._build()
        self._set_mode("URL")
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
        # col0 = sidebar historial (colapsable) · col1 = panel · col2 = salida
        self.configure(fg_color=T.BG)
        self.grid_columnconfigure(0, weight=0, minsize=0)
        self.grid_columnconfigure(1, weight=0, minsize=500)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(2, weight=1)   # fila 0 = topbar, fila 1 = linea

        # --- Barra superior (54px) + linea divisoria ---
        top = ctk.CTkFrame(self, fg_color=T.BG, corner_radius=0, height=T.TOPBAR_H)
        top.grid(row=0, column=0, columnspan=3, sticky="we")
        top.grid_propagate(False)
        top.grid_columnconfigure(2, weight=1)

        self.btn_history = ctk.CTkButton(
            top, text="☰  历史记录", width=104, height=28, font=T.font(12),
            corner_radius=T.RADIUS_BTN, fg_color="transparent", hover_color=T.BG_SUBTLE,
            text_color=T.TEXT, border_width=1, border_color=T.BORDER,
            command=self._toggle_history)
        self.btn_history.grid(row=0, column=0, padx=(T.PAD, 14), pady=13)

        brand = ctk.CTkFrame(top, fg_color="transparent")
        brand.grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(brand, text=APP_TITLE, font=T.font(14, "bold"),
                     text_color=T.TEXT).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(brand, text="音频 · 视频 · 网络链接", font=T.font(12),
                     text_color=T.TEXT_FAINT).grid(row=0, column=1, sticky="w", padx=(8, 0))

        chips = ctk.CTkFrame(top, fg_color="transparent")
        chips.grid(row=0, column=3, sticky="e", padx=(0, T.PAD))
        self.device_badge = StatusChip(
            chips, text=GPU_LABEL if gpu_available() else "CPU",
            state="ok" if gpu_available() else "pend")
        self.device_badge.grid(row=0, column=0, padx=(0, 6))
        StatusChip(chips, text=BACKEND_NAME, state="none").grid(row=0, column=1)

        line = ctk.CTkFrame(self, height=1, fg_color=T.BORDER, corner_radius=0)
        line.grid(row=1, column=0, columnspan=3, sticky="we")

        # Sidebar de historial (oculto por defecto)
        self.sidebar = HistoryPanel(self, on_open=self._open_history, on_delete=lambda _id: None)
        self.sidebar.grid(row=2, column=0, sticky="nsew", padx=(T.PAD, 8), pady=(T.PAD, T.PAD))
        self.sidebar.grid_remove()

        self._build_left()
        self._build_right()

    def _build_left(self):
        left = ctk.CTkScrollableFrame(
            self, fg_color="transparent", scrollbar_button_color=T.BG_CARD,
            scrollbar_button_hover_color=T.BORDER_HOV)
        left.grid(row=2, column=1, sticky="nsew", padx=(T.PAD, 8), pady=(T.PAD, T.PAD))
        left.grid_columnconfigure(0, weight=1)
        r = 0

        # Selector de modo
        # Segmentado a la macOS: pastilla blanca sobre riel gris. CTk usa un solo
        # text_color para ambos estados, asi que el seleccionado NO puede ser negro
        # (quedaria texto negro sobre negro): se distingue por elevacion, no por color.
        mode_by_label = {label: mode for mode, label in SOURCE_LABELS.items()}
        self.mode_seg = ctk.CTkSegmentedButton(
            left, values=list(mode_by_label), command=lambda label: self._set_mode(mode_by_label[label]),
            font=T.font(13), selected_color=T.BG, selected_hover_color=T.BG,
            unselected_color=T.BG_SUBTLE, unselected_hover_color=T.BG_CARD,
            fg_color=T.BG_SUBTLE, text_color=T.TEXT, text_color_disabled=T.TEXT_FAINT,
            corner_radius=T.RADIUS_BTN, border_width=2, height=34,
        )
        self.mode_seg.set(SOURCE_LABELS["URL"])
        self.mode_seg.grid(row=r, column=0, sticky="we", pady=(0, T.GAP)); r += 1

        # Entrada
        in_frame = ctk.CTkFrame(left, fg_color="transparent")
        in_frame.grid(row=r, column=0, sticky="we", pady=(0, T.GAP)); r += 1
        in_frame.grid_columnconfigure(0, weight=1)
        self.input_entry = ctk.CTkEntry(
            in_frame, font=T.font(13), height=38, fg_color=T.BG, text_color=T.TEXT,
            border_color=T.BORDER, border_width=1, corner_radius=T.RADIUS_BTN,
            placeholder_text="粘贴网络链接（例如 YouTube）",
            placeholder_text_color=T.TEXT_FAINT,
        )
        self.input_entry.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self.input_entry.bind("<Return>", lambda e: self._primary_input_action())
        self.input_entry.bind("<KeyRelease>", lambda e: self._sync_actions())
        self.input_btn = ghost_button(in_frame, "加载链接", self._primary_input_action,
                                      height=38, width=104)
        self.input_btn.grid(row=0, column=1)

        # Procesar varios archivos en cola. Va aca, junto a la entrada, porque
        # agregar mas videos es una ENTRADA: antes estaba en la fila de exportar
        # y nadie lo encontraba, que es exactamente lo que uno espera cuando una
        # accion de entrada se guarda entre las de salida.
        self._batch_row = r
        self.btn_batch = ghost_button(
            left, "+   批量处理文件", self._start_batch,
            height=34, font=T.font(12))
        self.btn_batch.grid(row=r, column=0, sticky="we", pady=(0, T.GAP)); r += 1

        # Preview (contenedor que conmuta skeleton <-> tarjeta)
        self.preview_holder = ctk.CTkFrame(left, fg_color="transparent")
        self.preview_holder.grid(row=r, column=0, sticky="we", pady=(0, T.GAP)); r += 1
        self.preview_holder.grid_columnconfigure(0, weight=1)
        self.preview = PreviewCard(self.preview_holder)
        self.skeleton = SkeletonPreview(self.preview_holder)
        self.preview.grid(row=0, column=0, sticky="we")

        # Opciones
        opt = ctk.CTkFrame(left, fg_color=T.BG, corner_radius=T.RADIUS,
                           border_width=1, border_color=T.BORDER)
        opt.grid(row=r, column=0, sticky="we", pady=(0, T.GAP)); r += 1
        opt.grid_columnconfigure(1, weight=1)
        SectionTitle(opt, "转录设置").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=T.PAD, pady=(T.PAD, 8))

        self.model_var = ctk.StringVar(value=DEFAULT_MODEL)
        self.lang_var = ctk.StringVar(value="自动识别")
        self.outlang_var = ctk.StringVar(value="保持原文")
        self.device_var = ctk.StringVar(value="自动")
        self._opt_row(opt, 1, "转录模型", self.model_var, AVAILABLE_MODELS)
        self._opt_row(opt, 2, "识别语言", self.lang_var, list(LANGUAGES.keys()))
        self._opt_row(opt, 3, "输出语言", self.outlang_var,
                      list(OUTPUT_LANGS.keys()), command=self._toggle_engine)
        self._opt_row(opt, 4, "运行设备", self.device_var, list(DEVICE_OPTIONS))

        # Resumen
        sum_row = ctk.CTkFrame(opt, fg_color="transparent")
        sum_row.grid(row=5, column=0, columnspan=2, sticky="we", padx=T.PAD, pady=(6, 4))
        sum_row.grid_columnconfigure(1, weight=1)
        self.summarize_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(sum_row, text="生成摘要", variable=self.summarize_var,
                      font=T.font(13), text_color=T.TEXT, progress_color=T.PRIMARY,
                      fg_color=T.BG_CARD, button_color=T.BG, button_hover_color=T.BG,
                      command=self._toggle_engine).grid(row=0, column=0, sticky="w")
        self.engine_var = ctk.StringVar(value="claude")
        self.engine_menu = option_menu(sum_row, summarizer.ENGINES, self.engine_var, width=140)
        self.engine_menu.grid(row=0, column=1, sticky="e")

        # Nivel de detalle del resumen
        ctk.CTkLabel(sum_row, text="摘要详略", font=T.font(13), text_color=T.TEXT_MUTED).grid(
            row=1, column=0, sticky="w", pady=(8, 0))
        self.detail_var = ctk.StringVar(value="详细")
        self.detail_menu = option_menu(sum_row, list(DETAILS.keys()), self.detail_var, width=180)
        self.detail_menu.grid(row=1, column=1, sticky="e", pady=(8, 0))
        ctk.CTkLabel(opt, text="", height=2).grid(row=6, column=0)

        # Acciones. Un solo boton primario: el que la mayoria va a apretar.
        act = ctk.CTkFrame(left, fg_color="transparent")
        act.grid(row=r, column=0, sticky="we", pady=(2, 0)); r += 1
        act.grid_columnconfigure((0, 1), weight=1)
        self.btn_transcribe = ghost_button(
            act, "仅转录", lambda: self._start(do_summary=False), height=44)
        self.btn_transcribe.grid(row=0, column=0, sticky="we", padx=(0, 6))
        self.btn_full = primary_button(
            act, "转录并生成摘要", lambda: self._start(do_summary=True),
            height=44, font=T.font(14, "bold"))
        self.btn_full.grid(row=0, column=1, sticky="we", padx=(6, 0))
        self.btn_cancel = danger_button(act, "取消", self._cancel, height=44)
        self.btn_course = ghost_button(act, "中文课程笔记", self._open_course, height=38)
        self.btn_course.grid(row=2, column=0, columnspan=2, sticky="we", pady=(6, 0))
        self._sync_actions()

    def _opt_row(self, parent, row, label, var, values, command=None):
        ctk.CTkLabel(parent, text=label, font=T.font(13), text_color=T.TEXT_MUTED).grid(
            row=row, column=0, sticky="w", padx=(T.PAD, 8), pady=4)
        menu = option_menu(parent, values, var, width=220)
        if command:
            menu.configure(command=lambda _v: command())
        menu.grid(row=row, column=1, sticky="e", padx=(0, T.PAD), pady=4)
        return menu

    def _sync_actions(self):
        """
        El texto del boton refleja lo que va a pasar. Un boton que siempre dice
        lo mismo desperdicia el mejor lugar de la interfaz.
        """
        course_path = self._course_source()
        if self.mode == "Video" or course_path:
            self.btn_course.grid()
            self.btn_course.configure(state="normal" if course_path and not self.busy else "disabled")
        else:
            self.btn_course.grid_remove()
        if self.busy:
            return
        ready = bool(self.source_path) if self.mode != "URL" else \
            bool(self.input_entry.get().strip())
        self.btn_full.configure(
            text="转录并生成摘要" if ready else "请先选择来源",
            state="normal" if ready else "disabled")
        self.btn_transcribe.configure(state="normal" if ready else "disabled")

    def _build_right(self):
        right = ctk.CTkFrame(self, fg_color="transparent")
        right.grid(row=2, column=2, sticky="nsew", padx=(8, T.PAD), pady=(T.PAD, T.PAD))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(2, weight=1)

        # Progreso: estado a la izquierda, dato mono a la derecha, barra de 2px.
        prog = ctk.CTkFrame(right, fg_color="transparent")
        prog.grid(row=0, column=0, sticky="we", pady=(0, T.GAP))
        prog.grid_columnconfigure(0, weight=1)
        self.stage_label = ctk.CTkLabel(prog, text="已就绪", font=T.font(13),
                                        text_color=T.TEXT, anchor="w")
        self.stage_label.grid(row=0, column=0, sticky="we", pady=(0, 6))
        self.progress_txt = ctk.CTkLabel(prog, text="", font=T.mono(11),
                                         text_color=T.TEXT_MUTED, anchor="e")
        self.progress_txt.grid(row=0, column=1, sticky="e", pady=(0, 6))
        self.progress = ctk.CTkProgressBar(prog, height=2, corner_radius=0,
                                           progress_color=T.OK, fg_color=T.BORDER)
        self.progress.grid(row=1, column=0, columnspan=2, sticky="we")
        self.progress.set(0)

        # Buscador (opera sobre la pestaña activa)
        search = ctk.CTkFrame(right, fg_color="transparent")
        search.grid(row=1, column=0, sticky="we", pady=(T.GAP, T.GAP))
        search.grid_columnconfigure(0, weight=1)
        self.search_entry = ctk.CTkEntry(
            search, placeholder_text="搜索当前标签页",
            placeholder_text_color=T.TEXT_FAINT, text_color=T.TEXT,
            font=T.font(12), height=32, fg_color=T.BG, border_color=T.BORDER,
            border_width=1, corner_radius=T.RADIUS_BTN)
        self.search_entry.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self.search_entry.bind("<Return>", lambda e: self._search_next())
        self.search_entry.bind("<KeyRelease>", self._search_key)
        self.search_count = ctk.CTkLabel(search, text="", font=T.mono(11),
                                         text_color=T.TEXT_MUTED, width=48)
        self.search_count.grid(row=0, column=1, padx=(0, 6))
        ghost_button(search, "▲", self._search_prev, height=32, width=32,
                     font=T.font(11)).grid(row=0, column=2, padx=(0, 4))
        ghost_button(search, "▼", self._search_next, height=32, width=32,
                     font=T.font(11)).grid(row=0, column=3)

        # Tabs de salida
        self.tabs = ctk.CTkTabview(
            right, fg_color=T.BG, border_width=1, border_color=T.BORDER,
            corner_radius=T.RADIUS,
            segmented_button_selected_color=T.BG,
            segmented_button_selected_hover_color=T.BG,
            segmented_button_unselected_color=T.BG_SUBTLE,
            segmented_button_unselected_hover_color=T.BG_CARD,
            segmented_button_fg_color=T.BG_SUBTLE,
            segmented_button_font=T.font(13),
            text_color=T.TEXT, text_color_disabled=T.TEXT_FAINT,
        )
        self.tabs.grid(row=2, column=0, sticky="nsew")
        for name in (TAB_TRANSCRIPT, TAB_SUMMARY, TAB_CHAT, TAB_LOG):
            self.tabs.add(name)
        self.txt_transcript = self._make_textbox(self.tabs.tab(TAB_TRANSCRIPT))
        self.txt_summary = self._make_textbox(self.tabs.tab(TAB_SUMMARY))
        self.terminal = self._build_log_tab(self.tabs.tab(TAB_LOG))
        self.txt_log = self.terminal.textbox
        self._build_chat_tab(self.tabs.tab(TAB_CHAT))
        self._search = {
            TAB_TRANSCRIPT: transcript_view.SearchController(self.txt_transcript),
            TAB_SUMMARY: transcript_view.SearchController(self.txt_summary),
            TAB_LOG: transcript_view.SearchController(self.txt_log),
        }

        # Exportar
        exp = ctk.CTkFrame(right, fg_color="transparent")
        exp.grid(row=3, column=0, sticky="we", pady=(T.GAP, 0))
        for i in range(7):
            exp.grid_columnconfigure(i, weight=1)
        specs = [
            ("文本 .txt", lambda: self._export("txt")),
            ("字幕 .srt", lambda: self._export("srt")),
            ("摘要 .md", lambda: self._export("md")),
            ("摘要 .pdf", lambda: self._export("pdf")),
            ("视频包", self._export_video_package),
            ("复制", self._copy_active),
            ("打开目录", self._open_out_dir),
        ]
        for i, (label, cmd) in enumerate(specs):
            # width chico: deja que el grid los estire y, con el sidebar abierto,
            # que se encojan en vez de cortar la etiqueta.
            ghost_button(exp, label, cmd, height=32, width=60, font=T.font(12)).grid(
                row=0, column=i, sticky="we", padx=(0 if i == 0 else 3, 0))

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
        fam = T._pick_font_family()
        self.txt_chat = ctk.CTkTextbox(
            tab, font=ctk.CTkFont(family=fam, size=12), wrap="word", fg_color=T.BG,
            text_color=T.TEXT, border_width=0, undo=False,
            scrollbar_button_color=T.BG_CARD, scrollbar_button_hover_color=T.BORDER_HOV)
        self.txt_chat.grid(row=0, column=0, columnspan=2, sticky="nsew", padx=10, pady=10)
        self.txt_chat.configure(state="disabled")

        inp = ctk.CTkFrame(tab, fg_color="transparent")
        inp.grid(row=1, column=0, sticky="we", padx=10, pady=(0, 10))
        inp.grid_columnconfigure(0, weight=1)
        self.chat_entry = ctk.CTkEntry(
            inp, placeholder_text="例如：讲者提到了哪些工具？",
            placeholder_text_color=T.TEXT_FAINT, text_color=T.TEXT,
            font=T.font(12), height=38, fg_color=T.BG, border_color=T.BORDER,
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
        fam = T._pick_mono_family() if mono else T._pick_font_family()
        # undo=False evita construir la pila de undo en cada insercion (mas rapido
        # con textos largos). El texto se divide en muchas lineas cortas (ver
        # _finalize_transcript / streaming) para que Tk no tenga que re-envolver una
        # sola linea logica gigante en cada scroll (causa principal del lag).
        tb = ctk.CTkTextbox(parent, font=ctk.CTkFont(family=fam, size=12), wrap="word",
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
        if self._stream_pending:
            pending, self._stream_pending = self._stream_pending, []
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
        tb.see("end")
        tb.configure(state="disabled")

    def _log(self, msg):
        # El terminal colorea cada linea segun su nivel (ok / aviso / error).
        self._ui(self.terminal.append, msg.rstrip() + "\n")

    def _stage(self, text, color=None):
        c = color or T.TEXT
        self._enqueue(lambda: self.stage_label.configure(text=text, text_color=c))

    def _progress(self, frac, status=None):
        # Solo guarda el ultimo valor; _drain_ui lo aplica (coalescing).
        self._pending_progress = (frac, status)

    def _apply_progress(self, frac, status):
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
            self.stage_label.configure(text=status, text_color=T.TEXT)

    # ---------------- modo de entrada ----------------
    def _set_mode(self, mode):
        self._close_course()
        self._course_history_video = None
        self.mode = mode
        self.mode_seg.set(SOURCE_LABELS[mode])
        if mode == "URL":
            self.input_entry.configure(placeholder_text="粘贴网络链接（例如 YouTube）")
            self.input_btn.configure(text="加载链接")
        elif mode == "Audio":
            self.input_entry.configure(placeholder_text="选择音频文件")
            self.input_btn.configure(text="浏览")
        else:
            self.input_entry.configure(placeholder_text="选择视频文件")
            self.input_btn.configure(text="浏览")
        self.source_path = None
        self.fetched_url = None
        self.meta = None
        self._current_cover = None
        self._source_ref = None
        # El lote abre un selector de archivos: no aplica al modo URL.
        if mode == "URL":
            self.btn_batch.grid_remove()
        else:
            self.btn_batch.grid()
        self._hide_skeleton()
        self.preview.show_hint()
        self._sync_actions()

    # ---- skeleton <-> preview ----
    def _show_skeleton(self):
        self.preview.grid_remove()
        self.skeleton.grid(row=0, column=0, sticky="we")
        self.skeleton.start()

    def _hide_skeleton(self):
        self.skeleton.stop()
        self.skeleton.grid_remove()
        self.preview.grid(row=0, column=0, sticky="we")

    def _primary_input_action(self):
        if self.busy:
            return
        if self.mode == "URL":
            url = self.input_entry.get().strip()
            if not url:
                messagebox.showwarning(APP_TITLE, "请先粘贴网络链接。")
                return
            self._probe_url(url)
        else:
            self._browse_file()

    def _browse_file(self):
        types = AUDIO_EXTS if self.mode == "Audio" else VIDEO_EXTS
        path = filedialog.askopenfilename(title=f"选择{SOURCE_LABELS[self.mode]}文件", filetypes=types)
        if not path:
            return
        self._close_course()
        self._course_history_video = None
        self.source_path = path
        self.input_entry.delete(0, "end")
        self.input_entry.insert(0, path)
        self._sync_actions()
        self._probe_local(path)

    # ---- probe unificado (corre en hilo, muestra skeleton) ----
    def _probe_url(self, url):
        self._close_course()
        self._course_history_video = None
        self._sync_actions()
        self._current_cover = None
        self._show_skeleton()
        self.input_btn.configure(state="disabled")
        threading.Thread(target=self._probe_url_worker, args=(url,), daemon=True).start()

    def _probe_url_worker(self, url):
        try:
            meta = downloader.fetch_info(url)
            self.meta = meta
            self.fetched_url = url
            self._source_ref = ("url", meta.get("webpage_url") or url)
            self._ui(lambda: (self._hide_skeleton(), self.preview.show_full(
                title=meta["title"], uploader=meta["uploader"], duration=meta["duration"],
                platform=meta["platform"], description=meta["description"])))
            if meta.get("thumbnail"):
                img = downloader.load_thumbnail_image(meta["thumbnail"])
                if img is not None:
                    self._current_cover = img
                    self._ui(self.preview.set_thumbnail, img)
        except Exception as e:
            self._ui(lambda: (self._hide_skeleton(), self.preview.show_hint("无法读取链接信息。")))
            self._ui(messagebox.showerror, APP_TITLE, f"无法加载链接。\n{e}")
        finally:
            self._ui(lambda: self.input_btn.configure(state="normal"))

    def _probe_local(self, path):
        self._current_cover = None
        self._show_skeleton()
        self.input_btn.configure(state="disabled")
        threading.Thread(target=self._probe_local_worker, args=(path,), daemon=True).start()

    def _probe_local_worker(self, path):
        try:
            m = media_meta.probe_local(path)
            self.meta = {"title": m["title"], "platform": m["kind"], "uploader": m["uploader"],
                         "duration": m["duration"], "kind": m["kind"]}
            self._source_ref = ("video" if m["kind"] == "Video" else "audio", path)
            cover = m["cover"]
            self._current_cover = cover
            if cover is not None:
                self._ui(lambda: (self._hide_skeleton(), self.preview.show_full(
                    title=m["title"], uploader=m["uploader"], duration=m["duration"],
                    platform=f"本地文件 · {source_label(m['kind'])}", description=None, cover=cover)))
            else:
                self._ui(lambda: (self._hide_skeleton(), self.preview.show_compact(
                    title=m["title"], kind=m["kind"], size_mb=m["size_mb"], duration=m["duration"])))
        except Exception as e:
            self._ui(self._hide_skeleton)
            self._ui(self.preview.show_hint, f"无法读取文件。\n{e}")
        finally:
            self._ui(lambda: self.input_btn.configure(state="normal"))

    def _toggle_engine(self):
        # El motor tambien lo usa la traduccion a idiomas distintos del ingles,
        # asi que no se deshabilita solo por apagar el resumen.
        on = self.summarize_var.get()
        needs_agent = OUTPUT_LANGS.get(self.outlang_var.get()) not in (None, "en")
        self.engine_menu.configure(state="normal" if (on or needs_agent) else "disabled")
        self.detail_menu.configure(state="normal" if on else "disabled")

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
        engine = self.engine_var.get()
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
        # Validacion de entrada
        if self.mode == "URL":
            url = self.input_entry.get().strip()
            if not url:
                messagebox.showwarning(APP_TITLE, "请先粘贴网络链接。")
                return
        else:
            if not self.source_path or not os.path.exists(self.source_path):
                messagebox.showwarning(APP_TITLE, "请先选择有效的文件。")
                return

        out_lang = OUTPUT_LANGS[self.outlang_var.get()]
        if not self._check_translation(out_lang):
            return

        # Leer TODOS los valores de Tk aqui (hilo principal). El worker no debe
        # tocar variables/widgets de Tkinter directamente (no es thread-safe).
        cfg = {
            "mode": self.mode,
            "url": self.input_entry.get().strip(),
            "source_path": self.source_path,
            "model": self.model_var.get(),
            "device": DEVICE_OPTIONS[self.device_var.get()],
            "language": LANGUAGES[self.lang_var.get()],
            "out_lang": out_lang,
            "engine": self.engine_var.get(),
            "detail": DETAILS[self.detail_var.get()],
            "do_summary": do_summary,
        }

        self.cancel_flag = False
        self._stream_pending = []
        self._pending_progress = None
        self._chat = []
        self._render_chat()
        self._set_busy(True)
        self._set_text(self.txt_transcript, "")
        self._set_text(self.txt_summary, "")
        threading.Thread(target=self._pipeline, args=(cfg,), daemon=True).start()

    def _pipeline(self, cfg):
        do_summary = cfg["do_summary"]
        try:
            meta = self.meta or {}
            # 1) Obtener audio
            if cfg["mode"] == "URL":
                url = cfg["url"]
                if self.fetched_url != url or not self.meta:
                    self._stage("正在读取来源信息…")
                    self._progress(None)
                    meta = downloader.fetch_info(url)
                    self.meta = meta
                    self.fetched_url = url
                    self._ui(lambda: (self._hide_skeleton(), self.preview.show_full(
                        title=meta["title"], uploader=meta["uploader"], duration=meta["duration"],
                        platform=meta["platform"], description=meta["description"])))
                self._source_ref = ("url", meta.get("webpage_url") or url)
                self._log(f"来源：{meta.get('title')}（{source_label(meta.get('platform'))}）")
                self._stage("正在下载音频…")
                self._progress(None)
                audio_path = downloader.download_audio(
                    url, os.path.join(self.out_dir, "downloads"),
                    progress_cb=lambda f, s: self._progress(f, s))
                self._log(f"音频已下载：{os.path.basename(audio_path)}")
            else:
                audio_path = cfg["source_path"]
                meta = self.meta or {"title": os.path.basename(audio_path)}
                self._source_ref = ("video" if cfg["mode"] == "Video" else "audio", audio_path)
                self._log(f"本地文件：{audio_path}")

            if self._cancelled():
                return

            # 2) Cargar modelo
            model = cfg["model"]
            device = cfg["device"]
            self._stage(f"正在加载模型 {model}…")
            self._progress(None)
            used = self.transcriber.load(model, device, log_cb=self._log)
            self._ui(lambda: self.device_badge.set(
                text=device_label(used), state="ok" if is_gpu(used) else "pend"))

            if self._cancelled():
                return

            # 3) Transcribir (con streaming)
            language = cfg["language"]
            out_lang = cfg.get("out_lang")
            # Whisper solo traduce hacia ingles; para ese destino sale gratis en
            # la misma pasada y con los timestamps exactos.
            native_translate = out_lang == "en"
            if native_translate:
                self._log("正在使用 Whisper 内置翻译转为英语。")
            self._stage("正在翻译为英语…" if native_translate else "正在转录…")
            self._progress(0.0)
            result = self.transcriber.transcribe(
                audio_path, language=language,
                segment_cb=lambda st, en, tx: self._stream_pending.append(tx + "\n"),
                progress_cb=lambda f, s: self._progress(f, s),
                cancel_check=self._cancelled,
                translate=native_translate,
                log_cb=self._log,
            )
            if native_translate:
                result["translated_to"] = "en"
            elif cfg["mode"] == "Video" and not self._cancelled():
                self._remember_course_original(audio_path, result["segments"], result.get("duration"))
            self.result = result
            self._result_source_ref = self._source_ref

            # Render final: una linea por segmento con [mm:ss] clicable. Muchas lineas
            # cortas -> Tk re-envuelve rapido (scroll fluido) y ademas cada timestamp
            # permite saltar a "ver el momento".
            segs = result["segments"]

            def _finalize_transcript():
                self._stream_pending.clear()  # descartar fragmentos pendientes
                transcript_view.render_transcript(self.txt_transcript, segs, self._on_timestamp)
            self._enqueue(_finalize_transcript)

            self._log(f"转录完成，共 {len(result['segments'])} 段，"
                      f"语言：{translator.lang_name(result.get('language')) or '未识别'}")
            self._ui(self.tabs.set, TAB_TRANSCRIPT)

            if self._cancelled():
                return

            # 3b) Traducir a un idioma que no sea ingles (Whisper no puede hacerlo:
            #     su tarea 'translate' produce ingles y nada mas). Se traduce
            #     segmento a segmento para que los timestamps sigan calzando.
            if out_lang and out_lang != "en":
                detected = (result.get("language") or "").lower()
                if detected == out_lang:
                    self._log(f"音频已经是{translator.lang_name(out_lang)}，直接使用转录结果。")
                else:
                    self._stage(f"正在翻译为{translator.lang_name(out_lang)}…")
                    self._progress(0.0)
                    self._ui(self.tabs.set, TAB_LOG)
                    result["segments"] = translator.translate_segments(
                        result["segments"], out_lang, engine=cfg["engine"],
                        progress_cb=lambda f, s: self._progress(f, s),
                        log_cb=self._log, cancel_check=self._cancelled)
                    result["text"] = " ".join(s["text"] for s in result["segments"]).strip()
                    result["translated_to"] = out_lang
                    segs = result["segments"]
                    self._enqueue(_finalize_transcript)
                    self._ui(self.tabs.set, TAB_TRANSCRIPT)

            if self._cancelled():
                return

            # 4) Resumen (opcional)
            if do_summary:
                engine = cfg["engine"]
                self._stage(f"正在使用 {engine} 生成摘要…")
                self._progress(0.0)
                self._ui(self.tabs.set, TAB_LOG)
                summary = summarizer.summarize(
                    result["segments"], engine=engine, detail=cfg["detail"],
                    progress_cb=lambda f, s: self._progress(f, s),
                    log_cb=self._log, cancel_check=self._cancelled,
                )
                self.summary_md = summary
                self._ui(lambda: mdview.render_markdown(self.txt_summary, summary))
                self._ui(self.tabs.set, TAB_SUMMARY)

            # 5) Guardar en historial (auto)
            if not self._cancelled():
                try:
                    self._save_to_history(cfg, meta, result)
                except Exception as e:
                    self._log(f"无法保存历史记录。{e}")

            self._stage("已完成", T.OK)
            self._progress(1.0, "已完成")
        except Exception as e:
            # Resumen y traduccion abortan lanzando RuntimeError("Cancelado."):
            # eso es el usuario apretando Cancelar, no una falla que reportar.
            if self._cancelled():
                self._log("用户取消了任务。")
                self._stage("已取消", T.PEND)
                self._progress(0.0, "已取消")
            else:
                tb = traceback.format_exc()
                self._log("错误：\n" + tb)
                self._stage("处理失败", T.ERR)
                self._ui(messagebox.showerror, APP_TITLE, f"处理失败。\n{e}")
        finally:
            self._ui(self._set_busy, False)

    def _cancelled(self):
        return self.cancel_flag

    def _cancel(self):
        self.cancel_flag = True
        self._stage("正在取消…", T.PEND)
        if self._course_job is not None and self._course_window is self._course_job:
            self._course_job.set_busy(True, "正在取消…")

    # ---------------- historial ----------------
    def _save_to_history(self, cfg, meta, result):
        hist_meta = {
            "title": meta.get("title") or "未命名",
            "kind": meta.get("kind") or (meta.get("platform") if cfg["mode"] == "URL" else cfg["mode"]),
            "platform": meta.get("platform") or cfg["mode"],
            "uploader": meta.get("uploader"),
            "duration": result.get("duration") or meta.get("duration") or 0,
            "source": cfg.get("url") or cfg.get("source_path"),
            "model": cfg.get("model"),
            "language": result.get("language") or cfg.get("language"),
            "translated_to": result.get("translated_to"),
            "engine": cfg.get("engine"),
            "detail": cfg.get("detail"),
        }
        jid = history.save_job(hist_meta, result["segments"], result["text"],
                               self.summary_md if cfg["do_summary"] else None,
                               self._current_cover)
        self._log(f"已保存到历史记录（{jid}）。")
        self._ui(self._refresh_history)

    def _refresh_history(self):
        try:
            self.sidebar.refresh()
        except Exception:
            pass

    def _toggle_history(self):
        if self._sidebar_open:
            self.sidebar.grid_remove()
            self.grid_columnconfigure(0, minsize=0)
            self._sidebar_open = False
        else:
            self.grid_columnconfigure(0, minsize=250)
            self.sidebar.grid()
            self.sidebar.refresh()
            self._sidebar_open = True

    def _open_history(self, jid):
        if self.busy:
            messagebox.showinfo(APP_TITLE, "请等待当前任务结束。")
            return
        data = history.load_job(jid)
        if not data:
            messagebox.showerror(APP_TITLE, "无法加载此历史记录。")
            return
        self._close_course()
        self._course_history_video = None
        m = data["meta"]
        self.meta = m
        self.result = {"text": data["text"], "segments": data["segments"],
                       "language": m.get("language"), "duration": m.get("duration") or 0,
                       "translated_to": m.get("translated_to")}
        self.summary_md = data["summary_md"]
        self.fetched_url = None
        self.source_path = None

        # Reconstruir source_ref para "ver el momento" desde el historial.
        src = m.get("source")
        self._source_ref = None
        if src:
            if str(src).startswith("http"):
                self._source_ref = ("url", src)
            elif (m.get("kind") or "").lower().startswith("v"):
                self._source_ref = ("video", src)
                self._course_history_video = src
            else:
                self._source_ref = ("audio", src)
        self._result_source_ref = self._source_ref
        if self._source_ref and self._source_ref[0] == "video" and not m.get("translated_to"):
            self._remember_course_original(src, data["segments"], m.get("duration"))
        self._sync_actions()

        cover = None
        if data["cover_path"]:
            try:
                from PIL import Image
                cover = Image.open(data["cover_path"]).convert("RGB")
            except Exception:
                cover = None
        self._current_cover = cover
        self._hide_skeleton()
        title = history.display_title(m.get("title"))
        if cover is not None:
            uploader = m.get("uploader")
            self.preview.show_full(title=title, uploader="未知作者" if uploader == "Desconocido" else uploader,
                                   duration=m.get("duration"), platform=m.get("platform"),
                                   description=None, cover=cover)
        else:
            self.preview.show_compact(title=title,
                                      kind=m.get("kind") or "Audio", duration=m.get("duration"))

        transcript_view.render_transcript(self.txt_transcript, data["segments"], self._on_timestamp)
        self._chat = []
        self._render_chat()
        if data["summary_md"]:
            mdview.render_markdown(self.txt_summary, data["summary_md"])
            self.tabs.set(TAB_SUMMARY)
        else:
            self._set_text(self.txt_summary, "")
            self.tabs.set(TAB_TRANSCRIPT)
        self._stage(f"已从历史记录加载：{title[:40]}", T.OK)
        self._progress(1.0, "已加载历史记录")

    def _set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.btn_transcribe.configure(state=state)
        self.btn_full.configure(state=state, text="正在处理…" if busy else "转录并生成摘要")
        self.input_btn.configure(state=state)
        self.btn_batch.configure(state=state)
        self.mode_seg.configure(state=state)
        if busy:
            self.btn_course.configure(state="disabled")
        if busy:
            self.btn_cancel.grid(row=1, column=0, columnspan=2, sticky="we", pady=(6, 0))
        else:
            self.btn_cancel.grid_forget()
            self._sync_actions()
            if self._prog_mode == "indeterminate":
                self._prog_mode = "determinate"
                self.progress.stop()
                self.progress.configure(mode="determinate")

    # ---------------- buscador ----------------
    def _active_search(self):
        return self._search.get(self.tabs.get())

    def _search_key(self, event):
        # No re-buscar con las flechas de navegacion (Return ya salta al siguiente).
        if event.keysym in ("Up", "Down", "Return"):
            return
        self._search_run()

    def _update_count(self, sc):
        n = len(sc.matches)
        self.search_count.configure(text=f"{sc.current()}/{n}" if n else
                                    ("0" if self.search_entry.get().strip() else ""))

    def _search_run(self):
        sc = self._active_search()
        if not sc:
            return
        sc.search(self.search_entry.get())
        self._update_count(sc)

    def _search_next(self):
        sc = self._active_search()
        if not sc:
            return
        if not sc.matches:
            self._search_run()
            return
        sc.next()
        self._update_count(sc)

    def _search_prev(self):
        sc = self._active_search()
        if sc and sc.matches:
            sc.prev()
            self._update_count(sc)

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
        engine = self.engine_var.get()
        threading.Thread(target=self._chat_worker, args=(q, engine), daemon=True).start()

    def _chat_worker(self, question, engine):
        try:
            ts = "\n".join(
                f"[{transcript_view._fmt_ts(s.get('start', 0))}] {s.get('text', '')}"
                for s in self.result["segments"])
            prompt = _QA_PROMPT.format(transcript=ts, question=question)
            ans = summarizer.run_cli(engine, prompt, timeout=300)
        except Exception as e:
            ans = f"_无法从 {engine} 获取回答。{e}_"

        def finish():
            if self._chat and self._chat[-1][0] == "t":
                self._chat.pop()
            self._chat.append(("a", (ans or "").strip() or "_暂无回答_"))
            self._render_chat()
            self._chat_busy = False
            self.chat_send_btn.configure(state="normal", text="提问")
        self._ui(finish)

    # ---------------- ver el momento (timestamp click) ----------------
    def _on_timestamp(self, seconds):
        ref = self._result_source_ref or self._source_ref
        secs = max(0.0, float(seconds or 0))
        ts = transcript_view._fmt_ts(secs)
        if not ref:
            self._stage("找不到关联的音视频来源，无法跳转。", T.PEND)
            return
        kind, target = ref
        if kind == "url":
            sep = "&" if "?" in target else "?"
            try:
                webbrowser.open(f"{target}{sep}t={int(secs)}")
                self._stage(f"正在打开视频并跳转到 {ts}…", T.OK)
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"无法打开浏览器。\n{e}")
        elif kind == "video":
            if not (target and os.path.exists(target)):
                messagebox.showwarning(APP_TITLE, "原路径中的视频文件已不存在。")
                return
            if (self._course_window is not None and self._course_timeline is not None
                    and self._same_source(self._course_window.video_path, target)):
                self._course_window.lift()
                self._course_window.seek(secs)
                return
            self._show_video_moment(target, secs)
        else:  # audio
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

        img_label = ctk.CTkLabel(win, text="正在读取视频画面…", fg_color=T.MUTED,
                                 corner_radius=8, text_color=T.FG_MUTED)
        img_label.pack(padx=16, pady=(16, 8), fill="both", expand=True)
        time_label = ctk.CTkLabel(win, text="", font=T.mono(15, "bold"), text_color=T.TEXT)
        time_label.pack(pady=(0, 2))
        txt_label = ctk.CTkLabel(win, text="", font=T.font(12), text_color=T.FG_MUTED,
                                 wraplength=700, justify="left")
        txt_label.pack(padx=16, pady=(0, 8))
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
                     font=T.font(12)).pack(side="left", padx=6)
        ghost_button(ctrl, "前进 5 秒", lambda: step(5), height=32, width=80,
                     font=T.font(12)).pack(side="left", padx=6)
        primary_button(ctrl, "在播放器中打开", lambda: open_path(path),
                       height=32, width=170, font=T.font(12)).pack(side="left", padx=6)

        refresh()
        win.after(60, win.lift)

    # ---------------- 中文课程笔记 ----------------
    @staticmethod
    def _same_source(first, second):
        return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))

    def _course_source(self):
        if self.source_path:
            path = self.source_path if self.mode == "Video" else None
        else:
            path = self._course_history_video
        return path if path and path.lower().endswith(".mp4") and os.path.isfile(path) else None

    def _remember_course_original(self, path, segments, duration):
        try:
            identity = course_input.source_identity(path)
        except (OSError, ValueError):
            return
        if segments:
            self._course_original = identity, [dict(cue) for cue in segments], duration

    def _open_course(self):
        if self.busy or self._chat_busy:
            return
        path = self._course_source()
        if not path:
            return
        if self._course_window is not None:
            self._course_window.lift()
            self._course_window.focus_set()
            return
        from core.course.timeline import load_cached_timeline
        from ui.course_window import CourseWindow

        try:
            directory = course_input.course_directory(self.out_dir, path)
            identity = course_input.source_identity(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("中文课程笔记", str(exc), parent=self)
            return
        cached = load_cached_timeline(path, directory)
        has_original = self._course_original and self._course_original[0] == identity
        if cached or has_original or (directory / "course-subtitles.json").is_file():
            subtitle_status = "有同源字幕可复用，也可导入 SRT。"
        else:
            subtitle_status = "可导入 SRT，或用中文转录。"
        self._course_window = CourseWindow(
            self, path, directory, subtitle_status, on_prepare=self._prepare_course,
            on_generate=self._generate_course, on_cancel=self._cancel, on_close=self._close_course,
            project_root=PROJECT_ROOT, on_style_draft=self._draft_course_style,
            on_restyle=self._restyle_course, on_redraw=self._redraw_course_diagram,
        )
        if cached:
            segments = [{k: cue[k] for k in ("start", "end", "text")} for cue in cached["segments"]]
            self._show_prepared_course(self._course_window, cached, segments, identity)
            from core.course.notes import load_latest_course_result

            previous = load_latest_course_result(directory, course_id=cached["course_id"])
            if previous is not None:
                self._course_window.set_result(previous, restore_choices=True)

    def _close_course(self):
        window = self._course_window
        if window is not None:
            if self._course_job is window:
                self._cancel()
            self._course_window = None
            self._course_timeline = None
            window.destroy()

    def _prepare_course(self, srt_path):
        from core.course.timeline import prepare_course

        window = self._course_window
        if window is None or self.busy or self._chat_busy:
            return
        path = window.video_path
        try:
            directory = course_input.course_directory(self.out_dir, path)
            identity = course_input.source_identity(path)
        except (OSError, ValueError) as exc:
            window.set_error(str(exc))
            return
        original = self._course_original
        model, device = self.model_var.get(), DEVICE_OPTIONS[self.device_var.get()]

        def work(report):
            info = video_index.probe_video(path)
            duration = info["duration"]
            if not info["has_video"]:
                raise ValueError("该 MP4 没有视频轨。")
            if srt_path:
                segments = course_input.read_srt(srt_path, duration)
            else:
                segments = course_input.load_subtitles(directory, identity, duration)
                if (not segments and original and original[0] == identity
                        and (not original[2] or not duration or abs(original[2] - duration) <= 0.5)):
                    segments = course_input.validate_segments(original[1], duration)
                if not segments:
                    if not info["has_audio"]:
                        raise ValueError("该 MP4 没有音轨，请导入对应 SRT。")
                    segments = self._transcribe_course(path, model, device, report)
                    if self._cancelled():
                        raise InterruptedError()
                    segments = course_input.validate_segments(segments, duration)
            if self._cancelled():
                raise InterruptedError()
            if course_input.source_identity(path) != identity:
                raise ValueError("源视频已变化，请重新打开课程窗口。")
            course_input.save_subtitles(directory, identity, segments)
            timeline = prepare_course(
                path, segments, directory, progress_cb=report, cancel_check=self._cancelled,
            )
            return timeline, segments, identity

        self._start_course_job(window, "prepare", work)

    def _transcribe_course(self, path, model, device, report):
        report(None, "正在加载转录模型…")
        active_device = self.transcriber.load(model, device, log_cb=self._log)

        def transcribe():
            if self._cancelled():
                raise InterruptedError()
            return self.transcriber.transcribe(
                path, language="zh", cancel_check=self._cancelled, log_cb=self._log,
                progress_cb=lambda fraction, _label: report(fraction, "正在转录中文…"),
            )["segments"]

        try:
            return transcribe()
        except RuntimeError as exc:
            device_error = any(word in str(exc).lower() for word in ("cuda", "cublas", "cudnn", "out of memory"))
            if active_device != "cuda" or not device_error or self._cancelled():
                raise
            self._log(f"CUDA: {exc}")
            report(None, "CUDA 转录失败，改用 CPU…")
            self.transcriber = Transcriber()
            self.transcriber.load(model, "cpu", log_cb=self._log)
            return transcribe()

    def _generate_course(self, selected_frames, model, style_id=None, layout="reading", diagram_type="tree",
                         *, reuse_result=None):
        from core.course.notes import generate_course_notes
        from core.course.styles import DEFAULT_STYLE_ID, load_style

        window, timeline = self._course_window, self._course_timeline
        if window is None or timeline is None or self.busy or self._chat_busy:
            return
        try:
            directory = course_input.course_directory(self.out_dir, window.video_path)
            identity = course_input.source_identity(window.video_path)
            style = load_style(PROJECT_ROOT, style_id or DEFAULT_STYLE_ID)
        except (OSError, ValueError) as exc:
            window.set_error(str(exc))
            return
        if not self._course_original or identity != self._course_original[0]:
            window.set_error("源视频已变化，请重新准备课程证据。")
            return
        if reuse_result is not None and (reuse_result.get("course_id") != timeline["course_id"]
                                        or reuse_result.get("timeline_cache_key") != timeline["cache_key"]):
            window.set_error("请打开与已保存结果对应的课程证据。")
            return
        selected = dict(selected_frames)

        def work(report):
            options = dict(model=model, style=style, layout=layout, diagram_type=diagram_type,
                           progress_cb=report, cancel_check=self._cancelled)
            if reuse_result is None:
                result = generate_course_notes(timeline, directory, selected, **options)
            else:
                from core.course.notes import regenerate_course_genre

                result = regenerate_course_genre(reuse_result, **options)
            return result, selected

        self._start_course_job(window, "generate", work)

    def _draft_course_style(self, request, mode, base_id, model):
        from core.course.styles import draft_style

        window = self._course_window
        if window is None:
            return
        if self.busy or self._chat_busy:
            window.set_style_error("当前任务结束后即可起草体裁风格。")
            return

        def work(_report):
            return draft_style(
                PROJECT_ROOT, request, mode=mode, base_id=base_id, model=model,
                cancel_check=self._cancelled,
            )

        self._start_course_job(window, "style", work)

    def _restyle_course(self, result, layout):
        from core.course.notes import restyle_course_notes

        window = self._course_window
        if window is None or self.busy or self._chat_busy:
            return

        def work(report):
            return restyle_course_notes(result, layout=layout, progress_cb=report,
                                        cancel_check=self._cancelled)

        self._start_course_job(window, "restyle", work)

    def _redraw_course_diagram(self, result, diagram_type, model, layout):
        from core.course.notes import regenerate_course_diagram

        window, timeline = self._course_window, self._course_timeline
        if window is None or timeline is None or self.busy or self._chat_busy:
            return
        if (result.get("course_id") != timeline["course_id"]
                or result.get("timeline_cache_key") not in (None, timeline.get("cache_key"))):
            window.set_error("请打开与已保存结果对应的课程证据。")
            return

        def work(report):
            if not self._course_original or course_input.source_identity(window.video_path) != self._course_original[0]:
                raise ValueError("源视频已变化，请重新准备课程证据。")
            return regenerate_course_diagram(
                result, diagram_type=diagram_type, model=model, layout=layout,
                progress_cb=report, cancel_check=self._cancelled,
            )

        self._start_course_job(window, "redraw", work)

    def _start_course_job(self, window, action, work):
        self._course_job = window
        self.cancel_flag = False
        self._pending_progress = None
        self._set_busy(True)
        self.btn_full.configure(text="正在处理课程…")
        label = {"prepare": "正在准备课程证据…", "generate": "正在生成中文笔记…",
                 "style": "正在起草体裁风格…", "restyle": "正在本地重新排版…",
                 "redraw": "正在用已保存的讲述单元更新导图…"}[action]
        window.set_busy(True, label)
        self._progress(None, label)

        last_progress = 0.0
        last_label = None

        def report(fraction, message):
            nonlocal last_progress, last_label
            now = time.monotonic()
            if message != last_label or now - last_progress >= 0.15:
                last_progress, last_label = now, message
                self._ui(self._show_course_progress, window, fraction, message)

        def run():
            result, error = None, None
            try:
                result = work(report)
            except Exception as exc:
                if not self._cancelled() and not isinstance(exc, InterruptedError):
                    error = str(exc)
                    self._log(traceback.format_exc())
            self._ui(self._finish_course_job, window, action, result, error)

        threading.Thread(target=run, daemon=True).start()

    def _show_course_progress(self, window, fraction, message):
        if self._course_job is window and not self._cancelled():
            self._apply_progress(fraction, message)
            if self._course_window is window:
                window.set_busy(True, message, fraction)

    def _finish_course_job(self, window, action, result, error):
        self._course_job = None
        self._set_busy(False)
        if self._close_after_course:
            self.destroy()
            return
        status = {"prepare": "课程证据已就绪", "generate": "课程笔记已生成",
                  "style": "体裁风格草稿已就绪", "restyle": "课程笔记已重新排版",
                  "redraw": "导图已更新"}[action]
        if error or result is None:
            status = "课程处理失败" if error else "课程处理已取消"
        self._apply_progress(1.0 if result is not None else 0.0, status)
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
            self._show_prepared_course(window, *result)
        elif result is not None and action == "generate":
            note_result, selection = result
            window.set_result(note_result, selection=selection)
        elif result is not None:
            window.set_result(result, action=action)

    def _show_prepared_course(self, window, timeline, segments, identity):
        self._course_timeline = timeline
        self._course_original = identity, segments, timeline["duration"]
        current = self.result and self.result.get("segments")
        source = ("video", timeline["source"])
        same_transcript = (self._result_source_ref == source and current == segments
                           and not self.result.get("translated_to"))
        if not same_transcript:
            self._result_source_ref = source
            self.result = {"segments": segments, "text": "\n".join(cue["text"] for cue in segments),
                           "duration": timeline["duration"]}
            self.summary_md = None
            self._set_text(self.txt_summary, "")
            self._chat = []
            self._render_chat()
            transcript_view.render_transcript(self.txt_transcript, segments, self._on_timestamp)
        window.set_timeline(timeline)

    # ---------------- exportar ----------------
    def _base_name(self):
        title = (self.meta or {}).get("title") or "transcripcion"
        return exporters.default_filename(title, "")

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
                exporters.save_md(path, self.summary_md, self.meta)
            elif kind == "pdf":
                exporters.save_pdf(path, self.summary_md, self.meta)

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
        ref = self._source_ref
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
            "model": self.model_var.get(),
            "device": DEVICE_OPTIONS[self.device_var.get()],
            "language": LANGUAGES[self.lang_var.get()],
            "title": (self.meta or {}).get("title") or os.path.basename(path),
        }
        self.cancel_flag = False
        self._set_busy(True)
        self._ui(self.tabs.set, TAB_LOG)
        threading.Thread(target=self._video_package_worker, args=(cfg,), daemon=True).start()

    def _video_package_worker(self, cfg):
        try:
            result = self.result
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

            self._stage("视频包已生成", T.OK)
            self._progress(1.0, "视频包已生成")
            self._ui(messagebox.showinfo, APP_TITLE,
                     f"视频包保存在以下位置：\n{pkg}\n\n可用 Claude Code 打开此目录。"
                     "目录中的 README 说明了文件格式及如何渲染剪辑。")
            self._ui(lambda: open_path(pkg))
        except Exception as e:
            if self._cancelled():
                self._log("用户取消了任务。")
                self._stage("已取消", T.PEND)
            else:
                self._log("错误：\n" + traceback.format_exc())
                self._stage("生成失败", T.ERR)
                self._ui(messagebox.showerror, APP_TITLE, f"无法生成视频包。\n{e}")
        finally:
            self._ui(self._set_busy, False)

    # ---------------- lote de videos ----------------
    def _start_batch(self):
        """Procesa varios videos en cola: un paquete por clip + indice del lote."""
        if self.busy:
            return
        paths = filedialog.askopenfilenames(
            title="选择要批量处理的文件", filetypes=VIDEO_EXTS + AUDIO_EXTS)
        if not paths:
            return
        cfg = {
            "paths": list(paths),
            "model": self.model_var.get(),
            "device": DEVICE_OPTIONS[self.device_var.get()],
            "language": LANGUAGES[self.lang_var.get()],
        }
        self.cancel_flag = False
        self._set_busy(True)
        self._ui(self.tabs.set, TAB_LOG)
        threading.Thread(target=self._batch_worker, args=(cfg,), daemon=True).start()

    def _batch_worker(self, cfg):
        try:
            n = len(cfg["paths"])
            self._log(f"批量任务共 {n} 个文件。")
            self._stage(f"正在加载模型 {cfg['model']}…")
            self._progress(None)
            used = self.transcriber.load(cfg["model"], cfg["device"],
                                         log_cb=self._log, word_timestamps=True)
            self._ui(lambda: self.device_badge.set(
                text=device_label(used), state="ok" if is_gpu(used) else "pend"))

            entries = []
            for i, path in enumerate(cfg["paths"], 1):
                if self._cancelled():
                    return
                name = os.path.basename(path)
                self._stage(f"正在转录 {i}/{n}：{name}")
                self._log(f"[{i}/{n}] {name}")
                try:
                    # El progreso de cada clip ocupa su franja dentro del total,
                    # para que la barra avance de punta a punta y no se reinicie.
                    base = (i - 1) / n
                    res = self.transcriber.transcribe(
                        path, language=cfg["language"], word_timestamps=True,
                        progress_cb=lambda f, s, b=base: self._progress(b + f / n, s),
                        cancel_check=self._cancelled, log_cb=self._log)
                    entries.append({"path": path, "result": res,
                                    "title": os.path.splitext(name)[0]})
                except Exception as e:
                    if self._cancelled():
                        return
                    self._log(f"    转录失败。{e}")

            if self._cancelled():
                return
            if not entries:
                raise RuntimeError("批量任务中的所有文件均转录失败。")

            self._stage("正在汇总批量结果…")
            self._progress(None)
            root = video_batch.build_batch(
                entries, self.out_dir, title="lote", log_cb=self._log,
                cancel_check=self._cancelled)

            self._stage("批量处理已完成", T.OK)
            self._progress(1.0, "批量处理已完成")
            self._ui(messagebox.showinfo, APP_TITLE,
                     f"批量结果保存在以下位置：\n{root}\n\n目录中的 README 列出了片段、检测到的录制段落和重录片段。")
            self._ui(lambda: open_path(root))
        except Exception as e:
            if self._cancelled():
                self._log("用户取消了任务。")
                self._stage("已取消", T.PEND)
            else:
                self._log("错误：\n" + traceback.format_exc())
                self._stage("批量处理失败", T.ERR)
                self._ui(messagebox.showerror, APP_TITLE, f"无法生成批量结果。\n{e}")
        finally:
            self._ui(self._set_busy, False)

    def _ask_save(self, ext):
        return filedialog.asksaveasfilename(
            title="保存文件", defaultextension=f".{ext}",
            initialfile=exporters.default_filename((self.meta or {}).get("title"), ext),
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
                if self.mode == "URL" and not self.input_entry.get():
                    self.input_entry.insert(0, clip.strip())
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


if __name__ == "__main__":
    app = TranscriberApp()
    app.mainloop()
