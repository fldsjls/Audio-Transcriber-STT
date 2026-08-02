#!/usr/bin/env bash
# Lanzador de Audio Transcriber STT (macOS / Linux)
set -euo pipefail
cd "$(dirname "$0")"

# Preferir el venv del proyecto si existe
if [ -x ".venv/bin/python" ]; then
    PY=".venv/bin/python"
else
    PY="${PYTHON:-python3}"
fi

# customtkinter necesita Tk; en Homebrew viene aparte del interprete.
if ! "$PY" -c "import tkinter" >/dev/null 2>&1; then
    ver="$("$PY" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
    echo "ERROR: este Python no tiene Tk (modulo 'tkinter'), la interfaz no puede arrancar." >&2
    echo "       En macOS con Homebrew:  brew install python-tk@${ver}" >&2
    exit 1
fi

exec "$PY" app.py
