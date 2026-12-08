"""
HistoryPanel: barra lateral con la lista de trabajos guardados. Cada fila muestra
mini-caratula (o tile de tipo), titulo, fecha y badge; click reabre, boton borrar elimina.
"""
import customtkinter as ctk

from . import theme as T
from .overflow import OverflowText
from .scrolling import ScrollViewport
from .widgets import source_label
from core import history


class HistoryPanel(ctk.CTkFrame):
    def __init__(self, master, on_open, on_delete=None):
        super().__init__(master, fg_color=T.BG, corner_radius=T.RADIUS,
                         border_width=2, border_color=T.BORDER)
        self.on_open = on_open
        self.on_delete = on_delete
        self._imgs = []  # mantener refs de CTkImage
        self._rendered_jobs = None

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._viewport = ScrollViewport(self)
        self._viewport.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)
        self._list = self._viewport.content

    def refresh(self):
        jobs = history.list_jobs()
        self._viewport.scroll_to_top()
        if jobs == self._rendered_jobs:
            return
        for w in self._list.winfo_children():
            w.grid_forget()
            w.destroy()
        self._imgs.clear()

        if jobs:
            for i, job in enumerate(jobs):
                self._make_row(i * 2, job, last=(i == len(jobs) - 1))
        else:
            self._empty = ctk.CTkLabel(
                self._list, text="暂无转录记录",
                font=T.font(12), text_color=T.TEXT_FAINT, wraplength=190, justify="center")
            self._empty.grid(row=0, column=0, sticky="we", padx=8, pady=22)
            self._viewport.bind_row(self._empty)
        self._rendered_jobs = jobs

    def _make_row(self, i, job, last=False):
        jid = job.get("id")
        row = ctk.CTkFrame(self._list, fg_color=T.BG, corner_radius=0)
        row.grid(row=i, column=0, sticky="we")
        row.grid_columnconfigure(1, weight=1)

        # Mini caratula o tile de tipo
        thumb = self._thumb_widget(row, job)
        thumb.grid(row=0, column=0, rowspan=2, padx=(10, 10), pady=11, sticky="nw")

        title = history.display_title(job.get("title"))
        lbl_t = ctk.CTkLabel(row, text="", width=0, height=18, font=T.font(12, "bold"),
                             text_color=T.TEXT, anchor="w")
        lbl_t.grid(row=0, column=1, sticky="ew", pady=(11, 0), padx=(0, 4))
        OverflowText(lbl_t).set(title)

        sub = history.human_date(job.get("created_at"))
        plat = source_label(job.get("platform") or job.get("kind"))
        if plat:
            sub = f"{sub} · {plat}" if sub else plat
        lbl_s = ctk.CTkLabel(row, text="", width=0, height=16, font=T.font(11),
                             text_color=T.TEXT_MUTED, anchor="w")
        lbl_s.grid(row=1, column=1, sticky="ew", pady=(1, 11), padx=(0, 4))
        OverflowText(lbl_s).set(sub)

        # Etiqueta: verde suave cuando hay resumen, nada cuando no (no decora)
        if job.get("has_summary"):
            ctk.CTkLabel(row, text=" 摘要 ", font=T.font(11),
                         fg_color=T.TAG_OK_BG, text_color=T.TAG_OK_FG,
                         corner_radius=T.RADIUS_PILL).grid(
                row=1, column=2, sticky="e", padx=(0, 8), pady=(1, 11))

        def delete_row():
            self._delete(jid)

        btn_x = ctk.CTkButton(row, text="✕", width=22, height=22, font=T.font(12),
                              fg_color="transparent", hover_color=T.BG_CARD,
                              text_color=T.TEXT_FAINT, corner_radius=T.RADIUS_BTN,
                              command=delete_row)
        btn_x.grid(row=0, column=2, padx=(0, 8), pady=(9, 0), sticky="ne")

        # Separador de 1px entre filas (patron "lista", no tarjetas sueltas)
        if not last:
            sep = ctk.CTkFrame(self._list, height=1, fg_color=T.BORDER, corner_radius=0)
            sep.grid(row=i + 1, column=0, sticky="we", padx=10)
            self._viewport.bind_row(sep)

        self._viewport.bind_row(row, lambda j=jid: self.on_open(j), exclude=(btn_x,))
        self._viewport.bind_row(btn_x, delete_row)

        kids = (thumb, lbl_t, lbl_s)
        for w in (row,) + kids:
            w.bind("<Enter>", lambda e, r=row: r.configure(fg_color=T.BG_SUBTLE), add="+")
            w.bind("<Leave>", lambda e, r=row: r.configure(fg_color=T.BG), add="+")
            try:
                w.configure(cursor="hand2")
            except Exception:
                pass

    def _thumb_widget(self, parent, job):
        jid = job.get("id")
        cp = history.cover_path(jid) if job.get("has_cover") else None
        if cp:
            try:
                from PIL import Image
                img = Image.open(cp).convert("RGB").resize((56, 32), Image.Resampling.LANCZOS)
                cimg = ctk.CTkImage(light_image=img, dark_image=img, size=(56, 32))
                self._imgs.append(cimg)
                return ctk.CTkLabel(parent, text="", image=cimg)
            except Exception:
                pass
        kind = (job.get("kind") or job.get("platform") or "").lower()
        label = source_label(kind)
        if label in ("音频", "视频", "链接"):
            tag = label
        elif job.get("platform") or "http" in kind or kind == "youtube":
            tag = "链接"
        else:
            tag = "音频"
        return ctk.CTkLabel(parent, text=tag, width=56, height=32, fg_color=T.BG_SUBTLE,
                            corner_radius=T.RADIUS_BTN, text_color=T.TEXT_MUTED,
                            font=T.font(11))

    def _delete(self, jid):
        history.delete_job(jid)
        if self.on_delete:
            self.on_delete(jid)
        self.refresh()
