"""Download preferences for network note evidence."""

import tkinter as tk

import customtkinter as ctk

from core.network_media import DownloadSettings, format_catalog, plan_download
from . import theme as T
from .overflow import OverflowText
from .widgets import ghost_button, option_menu


_MODES = {"优先视频": "video", "仅音频": "audio"}
_CODECS = {"自动": "auto", "H.264": "h264", "HEVC": "hevc", "AV1": "av1"}
_DEFAULT_AUDIO = "跟随来源"


class NetworkSettings(ctk.CTkFrame):
    def __init__(self, parent, *, advanced_expanded=False, on_advanced_change=None):
        super().__init__(parent, fg_color="transparent")
        self.grid_columnconfigure(0, weight=1)
        self._catalog = format_catalog({})
        self._audio_options = {_DEFAULT_AUDIO: None}
        self._resolution = 720
        self._enabled = True
        self._expanded = advanced_expanded
        self._on_advanced_change = on_advanced_change
        self._resolved = None
        self._mode = tk.StringVar(master=self, value="优先视频")
        self._quality = tk.StringVar(master=self, value="720p")
        self._codec = tk.StringVar(master=self, value="自动")
        self._audio = tk.StringVar(master=self, value=_DEFAULT_AUDIO)

        layout = ctk.CTkFrame(self, fg_color="transparent")
        layout.grid(row=0, column=0, sticky="ew")
        layout.grid_columnconfigure((0, 1), weight=1)
        self._mode_menu = option_menu(layout, list(_MODES), self._mode, width=112, command=self._update)
        self._mode_menu.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._quality_menu = option_menu(layout, ["720p"], self._quality, width=105,
                                         command=self._select_quality)
        self._quality_menu.grid(row=0, column=1, sticky="ew", padx=(4, 4))
        self._expand = ghost_button(layout, "高级 ▾", self._toggle_advanced, width=66, height=28)
        self._expand.grid(row=0, column=2, padx=(4, 0))

        self._advanced = ctk.CTkFrame(self, fg_color="transparent")
        self._advanced.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self._advanced, text="编码偏好", font=T.settings_font(),
                     text_color=T.TEXT_MUTED).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self._codec_menu = option_menu(self._advanced, list(_CODECS), self._codec, width=100,
                                      command=self._update)
        self._codec_menu.grid(row=0, column=1, sticky="ew")
        self._audio_label = ctk.CTkLabel(self._advanced, text="音轨", font=T.settings_font(),
                                         text_color=T.TEXT_MUTED)
        self._audio_menu = option_menu(self._advanced, [_DEFAULT_AUDIO], self._audio, width=100,
                                      command=self._update)
        self._show_advanced()

        self._detail_label = ctk.CTkLabel(self, text="", width=1, height=18, font=T.settings_font(),
                                          anchor="w", text_color=T.TEXT_MUTED)
        self._detail = OverflowText(self._detail_label, padding=0)
        self.set_metadata(None)

    def settings(self):
        return DownloadSettings(mode=_MODES[self._mode.get()], max_resolution=self._resolution,
                                codec=_CODECS[self._codec.get()], audio_track=self._audio_options[self._audio.get()])

    def set_metadata(self, metadata):
        catalog = format_catalog(metadata or {})
        same_source = catalog.source_key == self._catalog.source_key
        previous = self._audio_options.get(self._audio.get()) if same_source else None
        if not same_source:
            self._resolved = None
        self._catalog = catalog
        resolutions = sorted(set(catalog.resolutions) | {self._resolution}, reverse=True)
        self._quality_menu.configure(values=[f"{value}p" for value in resolutions])
        options = {_DEFAULT_AUDIO: None}
        for track in catalog.audio_tracks:
            label = track.label if track.label not in options else f"{track.label} ({track.id})"
            options[label] = track.id
        self._audio_options = options
        self._audio_menu.configure(values=list(options))
        self._audio.set(next((label for label, track in options.items() if track == previous), _DEFAULT_AUDIO))
        if catalog.audio_tracks:
            self._audio_label.grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(5, 0))
            self._audio_menu.grid(row=1, column=1, sticky="ew", pady=(5, 0))
        else:
            self._audio_label.grid_forget()
            self._audio_menu.grid_forget()
        self._update()

    def set_resolved_media(self, settings, media):
        if media.source_key != self._catalog.source_key:
            return
        paths = {path for path in (media.video_path, media.audio_path) if path is not None}
        try:
            size = sum(path.stat().st_size for path in paths) if paths else None
        except OSError:
            size = None
        detail = self._specification(media.video_id, media.audio_id, media.resolution, media.codec)
        details = [f"已下载 {detail}", self._size_label(size), *media.warnings]
        self._resolved = settings, " · ".join(filter(None, details))
        self._update()

    def _toggle_advanced(self):
        self._expanded = not self._expanded
        self._show_advanced()
        if self._on_advanced_change is not None:
            self._on_advanced_change(self._expanded)

    def _show_advanced(self):
        if self._expanded:
            self._advanced.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        else:
            self._advanced.grid_forget()
        self._expand.configure(text="高级 ▴" if self._expanded else "高级 ▾")

    def _select_quality(self, label):
        self._resolution = int(label.removesuffix("p"))
        self._update()

    def set_enabled(self, enabled):
        self._enabled = enabled
        self._update()

    def _update(self, _value=None):
        settings = self.settings()
        state = "normal" if self._enabled else "disabled"
        video_state = state if settings.mode == "video" else "disabled"
        for control in (self._mode_menu, self._audio_menu, self._expand):
            control.configure(state=state)
        self._quality_menu.configure(state=video_state)
        self._codec_menu.configure(state=video_state)
        if self._resolved and self._resolved[0] == settings:
            self._show_detail(self._resolved[1])
            return
        if not self._catalog.formats:
            self._show_detail("")
            return
        try:
            chosen = plan_download(self._catalog, settings)
        except ValueError as error:
            self._show_detail(str(error))
            return
        actual = self._specification(chosen.video_id, chosen.audio_id, chosen.resolution, chosen.codec)
        details = [actual, self._size_label(chosen.estimated_size, estimated=True), *chosen.warnings]
        self._show_detail(" · ".join(filter(None, details)))

    def _show_detail(self, text):
        self._detail.set(text)
        if text:
            self._detail_label.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        else:
            self._detail_label.grid_forget()

    @staticmethod
    def _specification(video_id, audio_id, resolution, codec):
        if video_id:
            codec = next((label for label, key in _CODECS.items() if key == codec), codec or "")
            return f"{resolution}p {codec}".strip() if resolution else codec or "视频"
        return "仅音频" if audio_id else "暂无可下载素材"

    @staticmethod
    def _size_label(size, *, estimated=False):
        if size is None:
            return ""
        return f"{'约 ' if estimated else ''}{size / (1024 * 1024):.1f} MB"
