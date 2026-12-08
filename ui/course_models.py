"""Select the AI CLI and model used by all main-window jobs."""

from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import simpledialog

import customtkinter as ctk

from core.ai_selection import AI_NAMES, AISelection, valid_model_id
from core.course.codex_runner import list_codex_models
from . import theme as T
from .overflow import FullTextHint
from .widgets import option_menu


_USE_CONFIG = "使用 CLI 配置"
_MANUAL = "手动输入模型 ID…"
_REFRESH = "刷新模型列表"
_ENGINE_BY_LABEL = {label: engine for engine, label in AI_NAMES.items()}


class AIModelChooser(ctk.CTkFrame):
    def __init__(self, parent, *, on_change, on_log):
        super().__init__(parent, fg_color="transparent")
        self._on_change = on_change
        self._on_log = on_log
        self._closed = Event()
        self._poll = None
        self._response = SimpleQueue()
        self._loading = set()
        self._models = {}
        self._defaults = {}
        self._selected = {}
        self._status = {}
        self._model_options = {}
        self._engine_var = tk.StringVar(master=self, value=AI_NAMES["codex"])
        self._model_var = tk.StringVar(master=self, value=_USE_CONFIG)

        self._engine_menu = option_menu(self, list(_ENGINE_BY_LABEL), self._engine_var,
                                        width=82, command=self._change_engine)
        self._engine_menu.grid(row=0, column=0, padx=(0, 4))
        self._status_hint = FullTextHint(self._engine_menu, self._status_text)
        self._model_menu = option_menu(self, [_USE_CONFIG, _MANUAL, _REFRESH], self._model_var,
                                       width=126, command=self._choose_model)
        self._model_menu.grid(row=0, column=1)
        self._sync_options()
        self.refresh()

    @property
    def engine(self):
        return _ENGINE_BY_LABEL[self._engine_var.get()]

    def selection(self):
        engine = self.engine
        model_id = self._selected.get(engine)
        model = (self._models.get(engine, {}).get(model_id) if model_id
                 else self._defaults.get(engine))
        display = model.display_name if model else None
        if display and not model_id:
            display += "（CLI 配置）"
        supports_images = None
        if model is not None and model.input_modalities is not None:
            supports_images = "image" in model.input_modalities
        return AISelection(engine, model_id, display, supports_images)

    def set_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        self._engine_menu.configure(state=state)
        self._model_menu.configure(state=state)

    def _status_text(self):
        return self._status.get(self.engine, ("", False))[0]

    def _set_status(self, engine, message, *, error=False):
        self._status[engine] = (message, error)
        if engine == self.engine:
            self._show_status()
        if error:
            self._on_log(f"{AI_NAMES[engine]} 模型：{message}")

    def _show_status(self):
        self._status_hint.hide()
        _, is_error = self._status.get(self.engine, ("", False))
        self._engine_menu.configure(text_color=T.ERR if is_error else T.TEXT)

    def _change_engine(self, _label):
        self._show_status()
        self._sync_options()
        if self.engine not in self._status:
            self.refresh()

    def _sync_options(self):
        engine = self.engine
        options = {_USE_CONFIG: None}
        selected = self._selected.get(engine)
        reserved = {_MANUAL, _REFRESH, _USE_CONFIG}
        for model in self._models.get(engine, {}).values():
            label = " ".join(model.display_name.split()) or model.id
            if model.input_modalities is not None and "image" not in model.input_modalities:
                label += "（仅文字）"
            if label in reserved:
                label = f"{label} · {model.id}"
            while label in reserved:
                label += " ·"
            reserved.add(label)
            options[label] = model.id
        if selected and selected not in options.values():
            label = f"手动 · {selected}"
            while label in reserved:
                label += " ·"
            options[label] = selected
        commands = [_MANUAL]
        if engine != "claude":
            commands.append(_REFRESH)
        self._model_options = options
        self._model_menu.configure(values=[*options, *commands])
        self._model_var.set(next(label for label, model_id in options.items() if model_id == selected))
        self._on_change(self.selection())

    def _choose_model(self, label):
        engine = self.engine
        if label == _MANUAL:
            hint = "输入模型 ID（供应商/模型）" if engine == "opencode" else "输入完整的模型 ID"
            result = simpledialog.askstring(f"{AI_NAMES[engine]} 模型", hint,
                                             initialvalue=self._selected.get(engine),
                                             parent=self.winfo_toplevel())
            if self._closed.is_set():
                return
            value = result.strip() if result else ""
            if value:
                if valid_model_id(engine, value):
                    self._selected[engine] = value
                else:
                    self._set_status(engine, "模型 ID 格式无效。", error=True)
        elif label == _REFRESH:
            self.refresh()
        else:
            self._selected[engine] = self._model_options[label]
        self._sync_options()

    def refresh(self):
        engine = self.engine
        if self._closed.is_set() or engine == "claude" or engine in self._loading:
            return
        self._loading.add(engine)
        self._set_status(engine, "正在查询可用模型…")
        Thread(target=self._query, args=(engine,), name=f"{engine}-model-catalog", daemon=True).start()
        if self._poll is None:
            self._poll = self.after(60, self._poll_response)

    def _query(self, engine):
        models, default, problem = None, None, None
        try:
            if engine == "codex":
                models = list_codex_models(cancel_check=self._closed.is_set)
            else:
                from core.course.ai_runner import list_opencode_models, opencode_default_model

                models = list_opencode_models(cancel_check=self._closed.is_set)
                default = opencode_default_model(cancel_check=self._closed.is_set)
        except (RuntimeError, OSError, ValueError) as error:
            problem = str(error) or "暂时无法读取模型列表。"
        self._response.put((engine, models, default, problem))

    def _poll_response(self):
        self._poll = None
        while True:
            try:
                engine, models, default, problem = self._response.get_nowait()
            except Empty:
                break
            self._loading.discard(engine)
            if models is not None:
                self._models[engine] = {
                    model.id: model for model in models
                    if model.input_modalities is None or "text" in model.input_modalities
                }
                self._defaults[engine] = default
            if not problem and not self._models.get(engine):
                problem = "没有可用的文字模型。"
            self._set_status(engine, problem or "", error=bool(problem))
            if engine == self.engine:
                self._sync_options()
        if self._loading:
            self._poll = self.after(60, self._poll_response)

    def destroy(self):
        self._closed.set()
        if self._poll is not None:
            self.after_cancel(self._poll)
        super().destroy()

