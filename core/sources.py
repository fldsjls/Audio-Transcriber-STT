"""
Deteccion de la plataforma/fuente de una URL a partir de su host.

Lista de dominios inspirada en el enum 'Platform' del proyecto Android de referencia
(all-in-one-android-video-downloaded). Solo sirve para etiquetar/mostrar un badge en
la UI; la capacidad real de descarga la aporta yt-dlp (>1000 sitios).
"""
import re
from urllib.parse import urlparse

# nombre_visible -> lista de fragmentos de host que lo identifican
_PLATFORMS = {
    "YouTube":      ["youtube.com", "youtu.be", "youtube-nocookie.com"],
    "Instagram":    ["instagram.com", "instagr.am"],
    "TikTok":       ["tiktok.com"],
    "X / Twitter":  ["twitter.com", "x.com", "t.co"],
    "Reddit":       ["reddit.com", "redd.it"],
    "Facebook":     ["facebook.com", "fb.watch", "fb.com"],
    "Vimeo":        ["vimeo.com"],
    "Twitch":       ["twitch.tv"],
    "Dailymotion":  ["dailymotion.com", "dai.ly"],
    "SoundCloud":   ["soundcloud.com"],
    "Bandcamp":     ["bandcamp.com"],
    "Pinterest":    ["pinterest.com", "pin.it"],
    "LinkedIn":     ["linkedin.com"],
    "Bilibili":     ["bilibili.com", "b23.tv"],
    "Rumble":       ["rumble.com"],
    "Odysee":       ["odysee.com"],
    "Kick":         ["kick.com"],
    "Streamable":   ["streamable.com"],
    "Telegram":     ["t.me", "telegram.me"],
    "Threads":      ["threads.net"],
    "Tumblr":       ["tumblr.com"],
    "VK":           ["vk.com"],
}

_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def is_url(text):
    return bool(text) and bool(_URL_RE.match(text.strip()))


def detect_platform(url):
    """Devuelve el nombre visible de la plataforma, o 'Enlace' si no se reconoce."""
    if not is_url(url):
        return None
    host = (urlparse(url.strip()).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    for name, fragments in _PLATFORMS.items():
        if any(frag in host for frag in fragments):
            return name
    return "Enlace"
