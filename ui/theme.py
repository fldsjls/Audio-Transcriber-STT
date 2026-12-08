"""
Sistema de diseno: paleta neutra monocroma, boton primario negro, tipografia
system-ui + mono, terminal oscuro con luces de macOS.

Principio rector: EL COLOR COMUNICA ESTADO, NUNCA DECORA. Toda la interfaz es
neutra; verde/ambar/rojo aparecen solo cuando dicen algo. Si un elemento tiene
color y no informa nada, va en gris.

Por eso hay dos tokens distintos donde antes habia uno solo:
  PRIMARY -> relleno del boton primario y de lo seleccionado (negro)
  OK      -> exito/progreso, un estado real (verde)
"""
import customtkinter as ctk

# --- Base neutra ---
BG          = "#FFFFFF"   # fondo de la app
BG_SUBTLE   = "#F3F3F3"   # hover de filas, fondo de chips e inputs
BG_CARD     = "#EBEBEB"   # superficies elevadas
TEXT        = "#0A0A0A"   # texto principal Y boton primario
TEXT_MUTED  = "#666666"   # metadatos, subtitulos
TEXT_FAINT  = "#AAAAAA"   # placeholders, estados vacios
BORDER      = "#E2E2E2"
BORDER_HOV  = "#999999"

# --- Estado (unico lugar donde hay color) ---
OK          = "#16A34A"
PEND        = "#D97706"
ERR         = "#DC2626"

# --- Primario: negro, no un color de marca ---
PRIMARY     = "#0A0A0A"
PRIMARY_HOV = "#2A2A2A"
PRIMARY_FG  = "#FFFFFF"

# --- Terminal (panel de salida) ---
TERM_BG     = "#2A2A2A"
TERM_BAR    = "#343434"   # rgba(255,255,255,.06) resuelto sobre TERM_BG
TERM_FG     = "#E3E3E3"   # rgba(255,255,255,.88)
TERM_MUTED  = "#8C8C8C"   # rgba(255,255,255,.55)
TERM_FAINT  = "#5E5E5E"   # rgba(255,255,255,.30)
TERM_LINE   = "#3D3D3D"   # separadores dentro del terminal
TERM_OK     = "#4ADE80"
TERM_ERR    = "#FF8B84"
TERM_WARN   = "#FBBF24"
LUZ_R       = "#FF5F56"
LUZ_A       = "#FFBD2E"
LUZ_V       = "#4ADE80"

# --- Etiquetas (pills) ---
TAG_OK_BG   = "#E8F6ED"
TAG_OK_FG   = "#16733D"
TAG_OK_BD   = "#CFE9DA"

# --- Resaltado de busqueda (marcar una coincidencia ES informar) ---
HL_BG       = "#FEF3C7"   # coincidencias
HL_CUR_BG   = "#FDE047"   # coincidencia actual

# --- Radios / espaciado ---
RADIUS      = 10   # tarjetas y listas
RADIUS_LG   = 14   # contenedores grandes (terminal)
RADIUS_BTN  = 6    # botones
RADIUS_PILL = 100  # chips
PAD         = 16
PAD_LG      = 22
GAP         = 10
TOPBAR_H    = 54   # altura de la barra superior

# ---------------------------------------------------------------------------
# Compatibilidad: nombres viejos que siguen usando algunos modulos.
# Se mantienen apuntando al token neutro que les corresponde.
# ---------------------------------------------------------------------------
SURFACE    = BG_SUBTLE
SURFACE_2  = BG_CARD
MUTED      = BG_SUBTLE
FG         = TEXT
FG_MUTED   = TEXT_MUTED
WARN       = PEND
DANGER     = ERR

_FONT_FAMILY = None
_MONO_FAMILY = None

# Prefer a face with both Chinese and Latin glyphs so controls and body text
# have the same typography without relying on per-character font fallback.
_SANS_CANDIDATES = (
    "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei",
    "WenQuanYi Micro Hei", "Inter", "SF Pro Text", "Segoe UI", "Roboto", "Helvetica",
)
_MONO_CANDIDATES = ("JetBrains Mono", "SF Mono", "Menlo", "Cascadia Mono",
                    "Consolas", "DejaVu Sans Mono", "Courier New")


def _first_installed(candidates, fallback):
    try:
        import tkinter.font as tkfont
        families = set(tkfont.families())
        for fam in candidates:
            if fam in families:
                return fam
    except Exception:
        pass
    return fallback


def _pick_font_family():
    global _FONT_FAMILY
    if not _FONT_FAMILY:
        _FONT_FAMILY = _first_installed(_SANS_CANDIDATES, "Helvetica")
    return _FONT_FAMILY


def _pick_mono_family():
    """Familia mono para metadatos, terminal y numeros."""
    global _MONO_FAMILY
    if not _MONO_FAMILY:
        _MONO_FAMILY = _first_installed(_MONO_CANDIDATES, "Courier")
    return _MONO_FAMILY


def font(size=13, weight="normal"):
    return ctk.CTkFont(family=_pick_font_family(), size=size, weight=weight)


def settings_font(size=12):
    """The regular type size used by buttons, labels, and menus."""
    return font(size)


def mono(size=12, weight="normal"):
    """Los metadatos van en mono: alinean entre filas y se leen como datos."""
    return ctk.CTkFont(family=_pick_mono_family(), size=size, weight=weight)


def init_appearance():
    from tkinter.font import nametofont

    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")   # se sobreescribe token a token
    family = _pick_font_family()
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
        nametofont(name).configure(family=family)
    _pick_mono_family()
