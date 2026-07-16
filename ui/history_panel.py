"""
HistoryPanel: barra lateral con la lista de trabajos guardados. Cada fila muestra
mini-caratula (o tile de tipo), titulo, fecha y badge; click reabre, boton borrar elimina.
"""
import os

import customtkinter as ctk

from . import theme as T
from core import history


class HistoryPanel(ctk.CTkFrame):
    def __init__(self, master, on_open, on_delete=None):
        super().__init__(master, fg_color=T.SURFACE, corner_radius=T.RADIUS)
        self.on_open = on_open
        self.on_delete = on_delete
        self._imgs = []  # mantener refs de CTkImage

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="we", padx=T.PAD, pady=(T.PAD, 6))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="Historial", font=T.font(15, "bold"),
                     text_color=T.FG).grid(row=0, column=0, sticky="w")
        self._count = ctk.CTkLabel(head, text="", font=T.font(11), text_color=T.FG_MUTED)
        self._count.grid(row=0, column=1, sticky="e")

        self._list = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self._list.grid(row=1, column=0, sticky="nsew", padx=(6, 2), pady=(0, T.PAD))
        self._list.grid_columnconfigure(0, weight=1)

        self._empty = ctk.CTkLabel(
            self._list, text="Aun no hay transcripciones guardadas.",
            font=T.font(11), text_color=T.FG_MUTED, wraplength=190, justify="left")

    def refresh(self):
        for w in self._list.winfo_children():
            w.grid_forget()
            w.destroy()
        self._imgs.clear()

        jobs = history.list_jobs()
        self._count.configure(text=str(len(jobs)) if jobs else "")
        if not jobs:
            self._empty = ctk.CTkLabel(
                self._list, text="Aun no hay transcripciones guardadas.",
                font=T.font(11), text_color=T.FG_MUTED, wraplength=190, justify="left")
            self._empty.grid(row=0, column=0, sticky="w", padx=8, pady=8)
            return

        for i, job in enumerate(jobs):
            self._make_row(i, job)

    def _make_row(self, i, job):
        jid = job.get("id")
        row = ctk.CTkFrame(self._list, fg_color=T.SURFACE_2, corner_radius=8)
        row.grid(row=i, column=0, sticky="we", pady=4, padx=2)
        row.grid_columnconfigure(1, weight=1)

        # Mini caratula o tile de tipo
        thumb = self._thumb_widget(row, job)
        thumb.grid(row=0, column=0, rowspan=2, padx=(8, 8), pady=8, sticky="nw")

        title = job.get("title") or "Sin titulo"
        lbl_t = ctk.CTkLabel(row, text=title, font=T.font(12, "bold"), text_color=T.FG,
                             anchor="w", justify="left", wraplength=150)
        lbl_t.grid(row=0, column=1, sticky="w", pady=(8, 0), padx=(0, 4))

        sub = history.human_date(job.get("created_at"))
        plat = job.get("platform") or job.get("kind") or ""
        if plat:
            sub = f"{sub}  ·  {plat}"
        if job.get("has_summary"):
            sub += "  ·  resumen"
        lbl_s = ctk.CTkLabel(row, text=sub, font=T.font(10), text_color=T.FG_MUTED,
                             anchor="w", justify="left")
        lbl_s.grid(row=1, column=1, sticky="w", pady=(0, 8), padx=(0, 4))

        # Boton borrar
        btn_x = ctk.CTkButton(row, text="✕", width=24, height=24, font=T.font(12, "bold"),
                              fg_color="transparent", hover_color=T.DANGER, text_color=T.FG_MUTED,
                              command=lambda j=jid: self._delete(j))
        btn_x.grid(row=0, column=2, padx=(0, 6), pady=(6, 0), sticky="ne")

        # Click en cualquier parte (menos el boton borrar) reabre
        for w in (row, thumb, lbl_t, lbl_s):
            w.bind("<Button-1>", lambda e, j=jid: self.on_open(j))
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
        tag = "VID" if kind.startswith("v") else ("URL" if "http" in kind or kind in (
            "youtube", "url") else "AUD")
        return ctk.CTkLabel(parent, text=tag, width=56, height=32, fg_color=T.MUTED,
                            corner_radius=6, text_color=T.ACCENT, font=T.font(11, "bold"))

    def _delete(self, jid):
        history.delete_job(jid)
        if self.on_delete:
            self.on_delete(jid)
        self.refresh()
