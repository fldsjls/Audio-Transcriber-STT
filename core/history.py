"""
Persistencia de trabajos (transcripciones + resumenes) en un almacen de ficheros.

Estructura:
  history/
    index.json                 # lista de entradas (recientes primero)
    <id>/
      meta.json                # metadata del trabajo
      transcript.txt           # texto plano
      segments.json            # [{start,end,text}] para timestamps/srt/recarga
      original-segments.json   # texto original (si se conservó aparte)
      summary.md               # resumen (si hay)
      cover.png                # miniatura (si hay)
"""
import os
import json
import uuid
import shutil
from datetime import datetime, date

_BASE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "history")
_INDEX = os.path.join(_BASE, "index.json")


def _ensure():
    os.makedirs(_BASE, exist_ok=True)


def _read_index():
    try:
        with open(_INDEX, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return []


def _write_index(entries):
    _ensure()
    tmp = _INDEX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _INDEX)


def job_dir(job_id):
    return os.path.join(_BASE, job_id)


def cover_path(job_id):
    p = os.path.join(job_dir(job_id), "cover.png")
    return p if os.path.isfile(p) else None


def save_job(meta, segments, text, summary_md=None, cover=None, *, original_segments=None):
    """
    Guarda un trabajo. `meta` es un dict (title, kind, platform, uploader, duration,
    source, model, language, engine, detail...). Devuelve el id generado.
    """
    _ensure()
    job_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    d = job_dir(job_id)
    os.makedirs(d, exist_ok=True)

    entry_meta = dict(meta or {})
    entry_meta["id"] = job_id
    entry_meta["created_at"] = datetime.now().isoformat(timespec="seconds")
    entry_meta["has_summary"] = bool(summary_md)

    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(entry_meta, f, ensure_ascii=False, indent=2)
    with open(os.path.join(d, "transcript.txt"), "w", encoding="utf-8") as f:
        f.write((text or "").strip() + "\n")
    with open(os.path.join(d, "segments.json"), "w", encoding="utf-8") as f:
        json.dump(segments or [], f, ensure_ascii=False)
    if original_segments is not None:
        with open(os.path.join(d, "original-segments.json"), "w", encoding="utf-8") as f:
            json.dump(original_segments, f, ensure_ascii=False)
    if summary_md:
        with open(os.path.join(d, "summary.md"), "w", encoding="utf-8") as f:
            f.write(summary_md.strip() + "\n")
    if cover is not None:
        try:
            cover.copy().convert("RGB").save(os.path.join(d, "cover.png"))
        except Exception:
            pass

    # Entrada ligera para el index (lista lateral).
    entries = _read_index()
    entries.insert(0, {
        "id": job_id,
        "title": entry_meta.get("title") or "未命名",
        "kind": entry_meta.get("kind") or entry_meta.get("platform") or "",
        "platform": entry_meta.get("platform") or "",
        "duration": entry_meta.get("duration") or 0,
        "created_at": entry_meta["created_at"],
        "has_summary": entry_meta["has_summary"],
        "has_cover": os.path.isfile(os.path.join(d, "cover.png")),
    })
    _write_index(entries)
    return job_id


def list_jobs():
    """Entradas del index (recientes primero)."""
    return _read_index()


def display_title(title):
    """Render the default title used by older history entries."""
    return "未命名" if not title or title == "Sin titulo" else title


def load_job(job_id):
    """Read a saved job, including the unmodified original transcript when recorded."""
    d = job_dir(job_id)
    if not os.path.isdir(d):
        return None
    try:
        with open(os.path.join(d, "meta.json"), "r", encoding="utf-8") as f:
            meta = json.load(f)
    except OSError:
        meta = {"id": job_id}
    try:
        with open(os.path.join(d, "segments.json"), "r", encoding="utf-8") as f:
            segments = json.load(f)
    except (OSError, json.JSONDecodeError):
        segments = []
    original_segments = None
    try:
        with open(os.path.join(d, "original-segments.json"), "r", encoding="utf-8") as f:
            original = json.load(f)
        if isinstance(original, list):
            original_segments = original
    except (OSError, ValueError):
        pass
    text = ""
    try:
        with open(os.path.join(d, "transcript.txt"), "r", encoding="utf-8") as f:
            text = f.read().strip()
    except OSError:
        pass
    summary_md = None
    sp = os.path.join(d, "summary.md")
    if os.path.isfile(sp):
        try:
            with open(sp, "r", encoding="utf-8") as f:
                summary_md = f.read().strip()
        except OSError:
            pass
    return {
        "meta": meta,
        "segments": segments,
        "original_segments": original_segments,
        "text": text,
        "summary_md": summary_md,
        "cover_path": cover_path(job_id),
    }


def delete_job(job_id):
    entries = [e for e in _read_index() if e.get("id") != job_id]
    _write_index(entries)
    try:
        shutil.rmtree(job_dir(job_id), ignore_errors=True)
    except Exception:
        pass


def human_date(iso):
    """Format a stored timestamp for the history panel."""
    try:
        dt = datetime.fromisoformat(iso)
    except (ValueError, TypeError):
        return ""
    today = date.today()
    delta = (today - dt.date()).days
    if delta == 0:
        return "今天 " + dt.strftime("%H:%M")
    if delta == 1:
        return "昨天 " + dt.strftime("%H:%M")
    return f"{dt.month}月{dt.day}日"
