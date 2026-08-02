"""
Audio Transcriber STT — App de escritorio para transcribir audio, video y URLs
(YouTube y +1000 sitios) con Whisper local, y resumir por trozos usando
CLIs headless (claude / codex / opencode).

El motor STT lo elige core.transcriber segun la plataforma: faster-whisper
(CUDA) en Windows/Linux, whisper.cpp (Metal) en macOS.

Ejecutar:  python app.py   (o ./run.sh / run.bat)
"""
import os
import sys
import queue
import threading
import traceback
import webbrowser

import customtkinter as ctk
from tkinter import filedialog, messagebox

from ui import theme as T
from ui.widgets import (PreviewCard, StatusChip, SectionTitle,
                        primary_button, ghost_button, danger_button, option_menu)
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

APP_TITLE = "Audio Transcriber STT"
AUDIO_EXTS = [("Audio", "*.mp3 *.wav *.m4a *.flac *.ogg *.opus *.aac *.wma"), ("Todos", "*.*")]
VIDEO_EXTS = [("Video", "*.mp4 *.mkv *.mov *.avi *.webm *.flv *.wmv *.m4v"), ("Todos", "*.*")]

LANGUAGES = {
    "Auto (detectar)": None, "Espanol": "es", "Ingles": "en", "Portugues": "pt",
    "Frances": "fr", "Aleman": "de", "Italiano": "it", "Japones": "ja",
}
DETAILS = {"Breve": "breve", "Detallado": "detallado", "Apuntes completos": "apuntes"}

# Idioma de salida. El mecanismo cambia segun el destino y se elige solo:
#   None -> no se traduce.
#   "en" -> tarea 'translate' del propio Whisper: gratis, misma pasada, y los
#           timestamps salen exactos. Whisper SOLO traduce hacia ingles.
#   otro -> se transcribe normal y despues se traduce con la CLI del agente.
OUTPUT_LANGS = {
    "Sin traducir": None, "Ingles": "en", "Espanol": "es", "Portugues": "pt",
    "Frances": "fr", "Aleman": "de", "Italiano": "it", "Japones": "ja",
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

_QA_PROMPT = """Eres un asistente que responde preguntas SOBRE la transcripcion de un audio/video.

Reglas:
- Responde en espanol, claro y concreto.
- Basate UNICAMENTE en la transcripcion. Si la respuesta no esta en ella, dilo explicitamente.
- Cuando sea util, cita el momento entre corchetes [mm:ss] de donde sale la informacion.
- No inventes datos.

--- TRANSCRIPCION (con timestamps) ---
{transcript}
--- FIN ---

PREGUNTA: {question}"""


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
            top, text="☰  Historial", width=104, height=28, font=T.font(12),
            corner_radius=T.RADIUS_BTN, fg_color="transparent", hover_color=T.BG_SUBTLE,
            text_color=T.TEXT, border_width=1, border_color=T.BORDER,
            command=self._toggle_history)
        self.btn_history.grid(row=0, column=0, padx=(T.PAD, 14), pady=13)

        brand = ctk.CTkFrame(top, fg_color="transparent")
        brand.grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(brand, text="Audio Transcriber", font=T.font(14, "bold"),
                     text_color=T.TEXT).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(brand, text="audio · video · YouTube", font=T.font(12),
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
        self.mode_seg = ctk.CTkSegmentedButton(
            left, values=["Audio", "Video", "URL"], command=self._set_mode,
            font=T.font(13), selected_color=T.BG, selected_hover_color=T.BG,
            unselected_color=T.BG_SUBTLE, unselected_hover_color=T.BG_CARD,
            fg_color=T.BG_SUBTLE, text_color=T.TEXT, text_color_disabled=T.TEXT_FAINT,
            corner_radius=T.RADIUS_BTN, border_width=2, height=34,
        )
        self.mode_seg.set("URL")
        self.mode_seg.grid(row=r, column=0, sticky="we", pady=(0, T.GAP)); r += 1

        # Entrada
        in_frame = ctk.CTkFrame(left, fg_color="transparent")
        in_frame.grid(row=r, column=0, sticky="we", pady=(0, T.GAP)); r += 1
        in_frame.grid_columnconfigure(0, weight=1)
        self.input_entry = ctk.CTkEntry(
            in_frame, font=T.font(13), height=38, fg_color=T.BG, text_color=T.TEXT,
            border_color=T.BORDER, border_width=1, corner_radius=T.RADIUS_BTN,
            placeholder_text="Pega una URL (YouTube, etc.)",
            placeholder_text_color=T.TEXT_FAINT,
        )
        self.input_entry.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self.input_entry.bind("<Return>", lambda e: self._primary_input_action())
        self.input_entry.bind("<KeyRelease>", lambda e: self._sync_actions())
        self.input_btn = ghost_button(in_frame, "Cargar", self._primary_input_action,
                                      height=38, width=104)
        self.input_btn.grid(row=0, column=1)

        # Procesar varios archivos en cola. Va aca, junto a la entrada, porque
        # agregar mas videos es una ENTRADA: antes estaba en la fila de exportar
        # y nadie lo encontraba, que es exactamente lo que uno espera cuando una
        # accion de entrada se guarda entre las de salida.
        self._batch_row = r
        self.btn_batch = ghost_button(
            left, "+   Varios archivos (procesar en cola)", self._start_batch,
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
        SectionTitle(opt, "Opciones").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=T.PAD, pady=(T.PAD, 8))

        self.model_var = ctk.StringVar(value=DEFAULT_MODEL)
        self.lang_var = ctk.StringVar(value="Auto (detectar)")
        self.outlang_var = ctk.StringVar(value="Sin traducir")
        self.device_var = ctk.StringVar(value="Auto")
        self._opt_row(opt, 1, "Modelo STT", self.model_var, AVAILABLE_MODELS)
        self._opt_row(opt, 2, "Idioma del audio", self.lang_var, list(LANGUAGES.keys()))
        self._opt_row(opt, 3, "Idioma de salida", self.outlang_var,
                      list(OUTPUT_LANGS.keys()), command=self._toggle_engine)
        self._opt_row(opt, 4, "Dispositivo", self.device_var, list(DEVICE_CHOICES.keys()))

        # Resumen
        sum_row = ctk.CTkFrame(opt, fg_color="transparent")
        sum_row.grid(row=5, column=0, columnspan=2, sticky="we", padx=T.PAD, pady=(6, 4))
        sum_row.grid_columnconfigure(1, weight=1)
        self.summarize_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(sum_row, text="Generar resumen", variable=self.summarize_var,
                      font=T.font(13), text_color=T.TEXT, progress_color=T.PRIMARY,
                      fg_color=T.BG_CARD, button_color=T.BG, button_hover_color=T.BG,
                      command=self._toggle_engine).grid(row=0, column=0, sticky="w")
        self.engine_var = ctk.StringVar(value="claude")
        self.engine_menu = option_menu(sum_row, summarizer.ENGINES, self.engine_var, width=140)
        self.engine_menu.grid(row=0, column=1, sticky="e")

        # Nivel de detalle del resumen
        ctk.CTkLabel(sum_row, text="Detalle", font=T.font(13), text_color=T.TEXT_MUTED).grid(
            row=1, column=0, sticky="w", pady=(8, 0))
        self.detail_var = ctk.StringVar(value="Detallado")
        self.detail_menu = option_menu(sum_row, list(DETAILS.keys()), self.detail_var, width=180)
        self.detail_menu.grid(row=1, column=1, sticky="e", pady=(8, 0))
        ctk.CTkLabel(opt, text="", height=2).grid(row=6, column=0)

        # Acciones. Un solo boton primario: el que la mayoria va a apretar.
        act = ctk.CTkFrame(left, fg_color="transparent")
        act.grid(row=r, column=0, sticky="we", pady=(2, 0)); r += 1
        act.grid_columnconfigure((0, 1), weight=1)
        self.btn_transcribe = ghost_button(
            act, "Solo transcribir", lambda: self._start(do_summary=False), height=44)
        self.btn_transcribe.grid(row=0, column=0, sticky="we", padx=(0, 6))
        self.btn_full = primary_button(
            act, "Transcribir + Resumir", lambda: self._start(do_summary=True),
            height=44, font=T.font(14, "bold"))
        self.btn_full.grid(row=0, column=1, sticky="we", padx=(6, 0))
        self.btn_cancel = danger_button(act, "Cancelar", self._cancel, height=44)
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
        if self.busy:
            return
        ready = bool(self.source_path) if self.mode != "URL" else \
            bool(self.input_entry.get().strip())
        self.btn_full.configure(
            text="Transcribir + Resumir" if ready else "Carga una fuente",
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
        self.stage_label = ctk.CTkLabel(prog, text="Listo.", font=T.font(13),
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
            search, placeholder_text="Buscar en la pestaña activa...",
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
        for name in ("Transcripcion", "Resumen", "Preguntar", "Registro"):
            self.tabs.add(name)
        self.txt_transcript = self._make_textbox(self.tabs.tab("Transcripcion"))
        self.txt_summary = self._make_textbox(self.tabs.tab("Resumen"))
        self.terminal = self._build_log_tab(self.tabs.tab("Registro"))
        self.txt_log = self.terminal.textbox
        self._build_chat_tab(self.tabs.tab("Preguntar"))
        self._search = {
            "Transcripcion": transcript_view.SearchController(self.txt_transcript),
            "Resumen": transcript_view.SearchController(self.txt_summary),
            "Registro": transcript_view.SearchController(self.txt_log),
        }

        # Exportar
        exp = ctk.CTkFrame(right, fg_color="transparent")
        exp.grid(row=3, column=0, sticky="we", pady=(T.GAP, 0))
        for i in range(7):
            exp.grid_columnconfigure(i, weight=1)
        specs = [
            ("Texto .txt", lambda: self._export("txt")),
            ("Subtitulos .srt", lambda: self._export("srt")),
            ("Resumen .md", lambda: self._export("md")),
            ("Resumen .pdf", lambda: self._export("pdf")),
            ("Paquete video", self._export_video_package),
            ("Copiar", self._copy_active),
            ("Abrir carpeta", self._open_out_dir),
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
        term = TerminalPanel(tab, title="registro")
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
            inp, placeholder_text="Pregunta sobre el video (ej: ¿qué herramientas mencionó?)...",
            placeholder_text_color=T.TEXT_FAINT, text_color=T.TEXT,
            font=T.font(12), height=38, fg_color=T.BG, border_color=T.BORDER,
            border_width=1, corner_radius=T.RADIUS_BTN)
        self.chat_entry.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self.chat_entry.bind("<Return>", lambda e: self._chat_send())
        self.chat_send_btn = primary_button(inp, "Preguntar", self._chat_send,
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
        self.mode = mode
        self.mode_seg.set(mode)
        if mode == "URL":
            self.input_entry.configure(placeholder_text="Pega una URL (YouTube, etc.)")
            self.input_btn.configure(text="Cargar")
        elif mode == "Audio":
            self.input_entry.configure(placeholder_text="Selecciona un archivo de audio...")
            self.input_btn.configure(text="Examinar")
        else:
            self.input_entry.configure(placeholder_text="Selecciona un archivo de video...")
            self.input_btn.configure(text="Examinar")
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
                messagebox.showwarning(APP_TITLE, "Pega una URL primero.")
                return
            self._probe_url(url)
        else:
            self._browse_file()

    def _browse_file(self):
        types = AUDIO_EXTS if self.mode == "Audio" else VIDEO_EXTS
        path = filedialog.askopenfilename(title=f"Selecciona {self.mode.lower()}", filetypes=types)
        if not path:
            return
        self.source_path = path
        self.input_entry.delete(0, "end")
        self.input_entry.insert(0, path)
        self._sync_actions()
        self._probe_local(path)

    # ---- probe unificado (corre en hilo, muestra skeleton) ----
    def _probe_url(self, url):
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
            self._ui(lambda: (self._hide_skeleton(),
                              self.preview.show_hint("No se pudo cargar la informacion.")))
            self._ui(lambda: messagebox.showerror(APP_TITLE, f"Error al cargar la URL:\n{e}"))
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
                    platform=f"Archivo · {m['kind']}", description=None, cover=cover)))
            else:
                self._ui(lambda: (self._hide_skeleton(), self.preview.show_compact(
                    title=m["title"], kind=m["kind"], size_mb=m["size_mb"], duration=m["duration"])))
        except Exception as e:
            self._ui(lambda: (self._hide_skeleton(),
                              self.preview.show_hint(f"No se pudo leer el archivo: {e}")))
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
                    f"El modelo '{model}' no sabe traducir: esta entrenado solo para\n"
                    f"transcribir, y si se le pide traduccion devuelve texto roto\n"
                    f"(sin dar error).\n\n"
                    f"¿Cambiar a '{TRANSLATE_FALLBACK}' para esta transcripcion?")
                if not ok:
                    return False
                self.model_var.set(TRANSLATE_FALLBACK)
            return True

        # Cualquier otro idioma va por la CLI del agente.
        engine = self.engine_var.get()
        if not summarizer.engine_available(engine):
            messagebox.showwarning(
                APP_TITLE,
                f"Traducir a un idioma distinto del ingles necesita una CLI de agente,\n"
                f"y '{engine}' no esta en el PATH.\n\n"
                f"Whisper por si solo unicamente traduce hacia ingles.")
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
                messagebox.showwarning(APP_TITLE, "Pega una URL primero.")
                return
        else:
            if not self.source_path or not os.path.exists(self.source_path):
                messagebox.showwarning(APP_TITLE, "Selecciona un archivo valido primero.")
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
            "device": DEVICE_CHOICES[self.device_var.get()],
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
                    self._stage("Obteniendo informacion de la fuente...")
                    self._progress(None)
                    meta = downloader.fetch_info(url)
                    self.meta = meta
                    self.fetched_url = url
                    self._ui(lambda: (self._hide_skeleton(), self.preview.show_full(
                        title=meta["title"], uploader=meta["uploader"], duration=meta["duration"],
                        platform=meta["platform"], description=meta["description"])))
                self._source_ref = ("url", meta.get("webpage_url") or url)
                self._log(f"Fuente: {meta.get('title')} ({meta.get('platform')})")
                self._stage("Descargando audio...")
                self._progress(None)
                audio_path = downloader.download_audio(
                    url, os.path.join(self.out_dir, "downloads"),
                    progress_cb=lambda f, s: self._progress(f, s))
                self._log(f"Audio descargado: {os.path.basename(audio_path)}")
            else:
                audio_path = cfg["source_path"]
                meta = self.meta or {"title": os.path.basename(audio_path)}
                self._source_ref = ("video" if cfg["mode"] == "Video" else "audio", audio_path)
                self._log(f"Archivo local: {audio_path}")

            if self._cancelled():
                return

            # 2) Cargar modelo
            model = cfg["model"]
            device = cfg["device"]
            self._stage(f"Cargando modelo {model}...")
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
                self._log("Traduciendo a ingles con el propio modelo (tarea 'translate').")
            self._stage("Traduciendo a ingles..." if native_translate else "Transcribiendo...")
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
            self.result = result

            # Render final: una linea por segmento con [mm:ss] clicable. Muchas lineas
            # cortas -> Tk re-envuelve rapido (scroll fluido) y ademas cada timestamp
            # permite saltar a "ver el momento".
            segs = result["segments"]

            def _finalize_transcript():
                self._stream_pending.clear()  # descartar fragmentos pendientes
                transcript_view.render_transcript(self.txt_transcript, segs, self._on_timestamp)
            self._enqueue(_finalize_transcript)

            self._log(f"Transcripcion lista: {len(result['segments'])} segmentos, "
                      f"idioma={result.get('language')}")
            self._ui(lambda: self.tabs.set("Transcripcion"))

            if self._cancelled():
                return

            # 3b) Traducir a un idioma que no sea ingles (Whisper no puede hacerlo:
            #     su tarea 'translate' produce ingles y nada mas). Se traduce
            #     segmento a segmento para que los timestamps sigan calzando.
            if out_lang and out_lang != "en":
                detected = (result.get("language") or "").lower()
                if detected == out_lang:
                    self._log(f"El audio ya esta en {translator.lang_name(out_lang)}; "
                              f"no se traduce.")
                else:
                    self._stage(f"Traduciendo a {translator.lang_name(out_lang)}...")
                    self._progress(0.0)
                    self._ui(lambda: self.tabs.set("Registro"))
                    result["segments"] = translator.translate_segments(
                        result["segments"], out_lang, engine=cfg["engine"],
                        progress_cb=lambda f, s: self._progress(f, s),
                        log_cb=self._log, cancel_check=self._cancelled)
                    result["text"] = " ".join(s["text"] for s in result["segments"]).strip()
                    result["translated_to"] = out_lang
                    segs = result["segments"]
                    self._enqueue(_finalize_transcript)
                    self._ui(lambda: self.tabs.set("Transcripcion"))

            if self._cancelled():
                return

            # 4) Resumen (opcional)
            if do_summary:
                engine = cfg["engine"]
                self._stage(f"Resumiendo con {engine}...")
                self._progress(0.0)
                self._ui(lambda: self.tabs.set("Registro"))
                summary = summarizer.summarize(
                    result["segments"], engine=engine, detail=cfg["detail"],
                    progress_cb=lambda f, s: self._progress(f, s),
                    log_cb=self._log, cancel_check=self._cancelled,
                )
                self.summary_md = summary
                self._ui(lambda: mdview.render_markdown(self.txt_summary, summary))
                self._ui(lambda: self.tabs.set("Resumen"))

            # 5) Guardar en historial (auto)
            if not self._cancelled():
                try:
                    self._save_to_history(cfg, meta, result)
                except Exception as e:
                    self._log(f"No se pudo guardar en historial: {e}")

            self._stage("Completado.", T.OK)
            self._progress(1.0, "Completado.")
        except Exception as e:
            # Resumen y traduccion abortan lanzando RuntimeError("Cancelado."):
            # eso es el usuario apretando Cancelar, no una falla que reportar.
            if self._cancelled():
                self._log("Cancelado por el usuario.")
                self._stage("Cancelado.", T.PEND)
                self._progress(0.0, "Cancelado.")
            else:
                tb = traceback.format_exc()
                self._log("ERROR:\n" + tb)
                self._stage("Error.", T.ERR)
                self._ui(lambda: messagebox.showerror(APP_TITLE, f"Ocurrio un error:\n{e}"))
        finally:
            self._ui(self._set_busy, False)

    def _cancelled(self):
        return self.cancel_flag

    def _cancel(self):
        self.cancel_flag = True
        self._stage("Cancelando...", T.PEND)

    # ---------------- historial ----------------
    def _save_to_history(self, cfg, meta, result):
        hist_meta = {
            "title": meta.get("title") or "Sin titulo",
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
        self._log(f"Guardado en historial (id {jid}).")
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
            messagebox.showinfo(APP_TITLE, "Espera a que termine el proceso actual.")
            return
        data = history.load_job(jid)
        if not data:
            messagebox.showerror(APP_TITLE, "No se pudo cargar ese elemento del historial.")
            return
        m = data["meta"]
        self.meta = m
        self.result = {"text": data["text"], "segments": data["segments"],
                       "language": m.get("language"), "duration": m.get("duration") or 0}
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
            else:
                self._source_ref = ("audio", src)

        cover = None
        if data["cover_path"]:
            try:
                from PIL import Image
                cover = Image.open(data["cover_path"]).convert("RGB")
            except Exception:
                cover = None
        self._current_cover = cover
        self._hide_skeleton()
        if cover is not None:
            self.preview.show_full(title=m.get("title"), uploader=m.get("uploader"),
                                   duration=m.get("duration"), platform=m.get("platform"),
                                   description=None, cover=cover)
        else:
            self.preview.show_compact(title=m.get("title") or "Sin titulo",
                                      kind=m.get("kind") or "Audio", duration=m.get("duration"))

        transcript_view.render_transcript(self.txt_transcript, data["segments"], self._on_timestamp)
        self._chat = []
        self._render_chat()
        if data["summary_md"]:
            mdview.render_markdown(self.txt_summary, data["summary_md"])
            self.tabs.set("Resumen")
        else:
            self._set_text(self.txt_summary, "")
            self.tabs.set("Transcripcion")
        title = (m.get("title") or "")[:40]
        self._stage(f"Cargado del historial: {title}", T.OK)
        self._progress(1.0, "Cargado del historial.")

    def _set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.btn_transcribe.configure(state=state)
        self.btn_full.configure(state=state, text="Transcribiendo..." if busy
                                else "Transcribir + Resumir")
        self.input_btn.configure(state=state)
        self.btn_batch.configure(state=state)
        self.mode_seg.configure(state=state)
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
                           "Hazle preguntas al video. Las respuestas se basan en la "
                           "transcripcion y citan los momentos [mm:ss].\n\n"
                           "(Primero transcribe algo, o abre un trabajo del historial.)")
            return
        md = ""
        for role, text in self._chat:
            if role == "q":
                md += f"**Tú:** {text}\n\n"
            elif role == "a":
                md += f"{text}\n\n---\n\n"
            else:  # pensando
                md += f"_{text}_\n\n"
        mdview.render_markdown(self.txt_chat, md)
        self.txt_chat._textbox.see("end")

    def _chat_send(self):
        if self._chat_busy:
            return
        q = self.chat_entry.get().strip()
        if not q:
            return
        if not self.result or not self.result.get("segments"):
            messagebox.showinfo(APP_TITLE, "Primero transcribe algo (o abre un trabajo del historial) para poder preguntar.")
            return
        self.chat_entry.delete(0, "end")
        self._chat.append(("q", q))
        self._chat.append(("t", "Pensando..."))
        self._render_chat()
        self._chat_busy = True
        self.chat_send_btn.configure(state="disabled", text="...")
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
            ans = f"_(Error al consultar {engine}: {e})_"

        def finish():
            if self._chat and self._chat[-1][0] == "t":
                self._chat.pop()
            self._chat.append(("a", (ans or "").strip() or "_(sin respuesta)_"))
            self._render_chat()
            self._chat_busy = False
            self.chat_send_btn.configure(state="normal", text="Preguntar")
        self._ui(finish)

    # ---------------- ver el momento (timestamp click) ----------------
    def _on_timestamp(self, seconds):
        ref = self._source_ref
        secs = int(seconds or 0)
        ts = transcript_view._fmt_ts(secs)
        if not ref:
            self._stage("No hay fuente asociada para saltar al momento.", T.PEND)
            return
        kind, target = ref
        if kind == "url":
            sep = "&" if "?" in target else "?"
            try:
                webbrowser.open(f"{target}{sep}t={secs}")
                self._stage(f"Abriendo el video en {ts}...", T.OK)
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"No se pudo abrir el navegador:\n{e}")
        elif kind == "video":
            if not (target and os.path.exists(target)):
                messagebox.showwarning(APP_TITLE, "El archivo de video ya no esta en su ruta.")
                return
            self._show_video_moment(target, secs)
        else:  # audio
            if target and os.path.exists(target):
                try:
                    open_path(target)
                    self._stage(f"Abriendo audio (momento {ts})...", T.OK)
                except Exception as e:
                    messagebox.showerror(APP_TITLE, f"No se pudo abrir el audio:\n{e}")
            else:
                self._stage("Audio no disponible en su ruta.", T.PEND)

    def _show_video_moment(self, path, seconds):
        win = ctk.CTkToplevel(self)
        win.title(f"Momento del video · {transcript_view._fmt_ts(seconds)}")
        win.configure(fg_color=T.BG)
        win.geometry("760x540")
        win.transient(self)
        state = {"sec": max(0, int(seconds)), "img": None}

        img_label = ctk.CTkLabel(win, text="Cargando frame...", fg_color=T.MUTED,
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
                if s.get("start", 0) <= sec:
                    best = s.get("text", "")
                else:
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
                img_label.configure(text="(sin frame)", image=None)

        def step(d):
            state["sec"] = max(0, state["sec"] + d)
            refresh()

        ghost_button(ctrl, "◀ -5s", lambda: step(-5), height=32, width=80,
                     font=T.font(12)).pack(side="left", padx=6)
        ghost_button(ctrl, "+5s ▶", lambda: step(5), height=32, width=80,
                     font=T.font(12)).pack(side="left", padx=6)
        primary_button(ctrl, "Abrir en reproductor", lambda: open_path(path),
                       height=32, width=170, font=T.font(12)).pack(side="left", padx=6)

        refresh()
        win.after(60, win.lift)

    # ---------------- exportar ----------------
    def _base_name(self):
        title = (self.meta or {}).get("title") or "transcripcion"
        return exporters.default_filename(title, "")

    def _export(self, kind):
        try:
            if kind in ("txt", "srt") and not self.result:
                return self._warn_empty("transcripcion")
            if kind in ("md", "pdf") and not self.summary_md:
                return self._warn_empty("resumen")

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

            self._stage(f"Guardado: {os.path.basename(path)}", T.OK)
        except Exception as e:
            messagebox.showerror(APP_TITLE, f"No se pudo guardar:\n{e}")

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
                "El paquete de video necesita el archivo local.\n\n"
                "Con una URL, primero descarga el video y abrilo en modo Video.")
            return
        path = ref[1]
        if not (path and os.path.exists(path)):
            messagebox.showwarning(APP_TITLE, "El archivo ya no esta en su ruta.")
            return
        if not self.result or not self.result.get("segments"):
            return self._warn_empty("transcripcion")

        cfg = {
            "path": path,
            "model": self.model_var.get(),
            "device": DEVICE_CHOICES[self.device_var.get()],
            "language": LANGUAGES[self.lang_var.get()],
            "title": (self.meta or {}).get("title") or os.path.basename(path),
        }
        self.cancel_flag = False
        self._set_busy(True)
        self._ui(lambda: self.tabs.set("Registro"))
        threading.Thread(target=self._video_package_worker, args=(cfg,), daemon=True).start()

    def _video_package_worker(self, cfg):
        try:
            result = self.result
            if not result.get("words"):
                self._log("La transcripcion actual no tiene indice por palabra; "
                          "se rehace con alineacion por palabra.")
                self._stage("Alineando palabras...")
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

            self._stage("Armando paquete de video...")
            self._progress(None)
            pkg = video_index.build_package(
                cfg["path"], result, self.out_dir, title=cfg["title"],
                meta={"model": cfg["model"]}, log_cb=self._log)

            self._stage("Paquete de video listo.", T.OK)
            self._progress(1.0, "Paquete de video listo.")
            self._ui(lambda: messagebox.showinfo(
                APP_TITLE, f"Paquete generado en:\n{pkg}\n\n"
                           f"Abrilo con Claude Code: el README de adentro explica "
                           f"el formato y como renderizar las ediciones."))
            self._ui(lambda: open_path(pkg))
        except Exception as e:
            if self._cancelled():
                self._log("Cancelado por el usuario.")
                self._stage("Cancelado.", T.PEND)
            else:
                self._log("ERROR:\n" + traceback.format_exc())
                self._stage("Error.", T.ERR)
                self._ui(lambda: messagebox.showerror(
                    APP_TITLE, f"No se pudo generar el paquete:\n{e}"))
        finally:
            self._ui(self._set_busy, False)

    # ---------------- lote de videos ----------------
    def _start_batch(self):
        """Procesa varios videos en cola: un paquete por clip + indice del lote."""
        if self.busy:
            return
        paths = filedialog.askopenfilenames(
            title="Selecciona los videos del lote", filetypes=VIDEO_EXTS + AUDIO_EXTS)
        if not paths:
            return
        cfg = {
            "paths": list(paths),
            "model": self.model_var.get(),
            "device": DEVICE_CHOICES[self.device_var.get()],
            "language": LANGUAGES[self.lang_var.get()],
        }
        self.cancel_flag = False
        self._set_busy(True)
        self._ui(lambda: self.tabs.set("Registro"))
        threading.Thread(target=self._batch_worker, args=(cfg,), daemon=True).start()

    def _batch_worker(self, cfg):
        try:
            n = len(cfg["paths"])
            self._log(f"Lote: {n} archivo(s).")
            self._stage(f"Cargando modelo {cfg['model']}...")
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
                self._stage(f"Transcribiendo {i}/{n}: {name}")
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
                    self._log(f"    FALLO al transcribir: {e}")

            if self._cancelled():
                return
            if not entries:
                raise RuntimeError("Ningun archivo del lote se pudo transcribir.")

            self._stage("Armando el lote...")
            self._progress(None)
            root = video_batch.build_batch(
                entries, self.out_dir, title="lote", log_cb=self._log,
                cancel_check=self._cancelled)

            self._stage("Lote listo.", T.OK)
            self._progress(1.0, "Lote listo.")
            self._ui(lambda: messagebox.showinfo(
                APP_TITLE, f"Lote generado en:\n{root}\n\n"
                           f"El README de adentro lista los clips, las sesiones "
                           f"detectadas y las retomas."))
            self._ui(lambda: open_path(root))
        except Exception as e:
            if self._cancelled():
                self._log("Cancelado por el usuario.")
                self._stage("Cancelado.", T.PEND)
            else:
                self._log("ERROR:\n" + traceback.format_exc())
                self._stage("Error.", T.ERR)
                self._ui(lambda: messagebox.showerror(
                    APP_TITLE, f"No se pudo generar el lote:\n{e}"))
        finally:
            self._ui(self._set_busy, False)

    def _ask_save(self, ext):
        return filedialog.asksaveasfilename(
            title="Guardar", defaultextension=f".{ext}",
            initialfile=exporters.default_filename((self.meta or {}).get("title"), ext),
            initialdir=self.out_dir, filetypes=[(ext.upper(), f"*.{ext}"), ("Todos", "*.*")])

    def _warn_empty(self, what):
        messagebox.showinfo(APP_TITLE, f"Aun no hay {what} para exportar.")

    def _copy_active(self):
        tab = self.tabs.get()
        if tab == "Resumen" and self.summary_md:
            text = self.summary_md          # copiar el Markdown crudo, no el render
        else:
            tb = {"Transcripcion": self.txt_transcript, "Resumen": self.txt_summary,
                  "Registro": self.txt_log}.get(tab, self.txt_transcript)
            text = tb.get("1.0", "end").strip()
        if not text:
            return self._warn_empty("contenido")
        self.clipboard_clear()
        self.clipboard_append(text)
        self._stage("Copiado al portapapeles.", T.OK)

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
            if not messagebox.askyesno(APP_TITLE, "Hay un proceso en curso. ¿Salir de todos modos?"):
                return
            self.cancel_flag = True
        self.destroy()


if __name__ == "__main__":
    app = TranscriberApp()
    app.mainloop()
