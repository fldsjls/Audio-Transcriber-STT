"""
Sistema de diseno (dark slate + acento verde) derivado del skill ui-ux-pro-max.
Tokens de color, tipografia y espaciado usados por toda la interfaz.
"""
import customtkinter as ctk

# --- Paleta (Dark Mode / OLED, WCAG AAA) ---
BG          = "#0F172A"   # fondo ventana (slate-950)
SURFACE     = "#1E293B"   # tarjetas / paneles (slate-800)
SURFACE_2   = "#273349"   # elementos anidados
MUTED       = "#334155"   # inputs / hover suave (slate-700)
BORDER      = "#475569"   # bordes (slate-600)
FG          = "#F8FAFC"   # texto principal
FG_MUTED    = "#94A3B8"   # texto secundario (slate-400)
ACCENT      = "#22C55E"   # CTA / acento (green-500)
ACCENT_HOV  = "#16A34A"   # hover del acento (green-600)
ACCENT_FG   = "#04120A"   # texto sobre acento
INFO        = "#38BDF8"   # informativo (sky-400)
WARN        = "#FBBF24"   # advertencia (amber-400)
DANGER      = "#EF4444"   # error / destructivo

# --- Radios / espaciado ---
RADIUS = 12
PAD    = 16
GAP    = 10

_FONT_FAMILY = None  # se resuelve en runtime


def _pick_font_family():
    """Inter si esta instalada; si no, Segoe UI (Windows) como fallback limpio."""
    global _FONT_FAMILY
    if _FONT_FAMILY:
        return _FONT_FAMILY
    try:
        import tkinter.font as tkfont
        families = set(tkfont.families())
        for fam in ("Inter", "Segoe UI Variable", "Segoe UI", "Roboto", "Helvetica"):
            if fam in families:
                _FONT_FAMILY = fam
                return fam
    except Exception:
        pass
    _FONT_FAMILY = "Segoe UI"
    return _FONT_FAMILY


def font(size=13, weight="normal"):
    return ctk.CTkFont(family=_pick_font_family(), size=size, weight=weight)


def init_appearance():
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("green")
    _pick_font_family()
