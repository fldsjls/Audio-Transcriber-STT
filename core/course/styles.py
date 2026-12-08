"""Read and manage the course genre Skills installed in the current project."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock

import yaml

from .ai_runner import run_course_ai
from .codex_runner import run_codex


DEFAULT_STYLE_ID = "course-style-standard"
LAYOUT_CHOICES = {
    "follow": "跟随 Skill",
    "reading": "清爽阅读",
    "compact": "紧凑复习",
    "print": "打印友好",
}
_BUILTINS = (DEFAULT_STYLE_ID, "course-style-lecture")
_STYLE_ID = re.compile(r"course-style-[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)
_HEX = re.compile(r"#[0-9a-fA-F]{6}", re.ASCII)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_THEME_FIELDS = {"layout", "accent", "font_size", "line_height"}
_STYLE_MODES = {"new", "copy", "edit"}
_STYLE_LOCK = RLock()


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


_STRING = {"type": "string"}
_NUMBER = {"type": "number"}
_DRAFT_SCHEMA = _object({
    "id": _STRING, "title": _STRING, "description": _STRING, "instructions": _STRING,
    "theme": _object({"layout": _STRING, "accent": _STRING, "font_size": _NUMBER,
                      "line_height": _NUMBER}),
})


def _style_id(value):
    if not isinstance(value, str) or len(value) > 58 or not _STYLE_ID.fullmatch(value):
        raise ValueError("Skill 名称必须以 course-style- 开头，只用英文字母小写、数字和连字符。")
    return value


def _text(value, label, limit, *, multiline=False):
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是文本。")
    value = value.strip()
    if (not value or len(value) > limit or _CONTROL.search(value)
            or (not multiline and ("\n" in value or "\r" in value))):
        raise ValueError(f"{label}无效，长度须为 1 至 {limit} 字。")
    return value


def _number(value, label, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{label}须在 {minimum} 至 {maximum} 之间。")
    return value


def _theme(value):
    if not isinstance(value, dict) or set(value) not in (_THEME_FIELDS, _THEME_FIELDS | {"map_layout"}):
        raise ValueError("视觉版式配置需要指定排版、强调色、字号与行距。")
    layout, accent = (value[key] for key in ("layout", "accent"))
    if layout not in ("reading", "compact", "print"):
        raise ValueError("排版须为 reading、compact 或 print。")
    if not isinstance(accent, str) or not _HEX.fullmatch(accent):
        raise ValueError("强调色须为六位十六进制颜色，例如 #355E67。")
    theme = {"layout": layout, "accent": accent.lower(),
             "font_size": _number(value["font_size"], "字号", 10, 24),
             "line_height": _number(value["line_height"], "行距", 1.2, 2.2)}
    if "map_layout" in value:
        if value["map_layout"] not in ("tree", "radial"):
            raise ValueError("旧导图布局须为 tree 或 radial。")
        theme["map_layout"] = value["map_layout"]
    return theme


def _direct(path):
    if path.resolve() != path:
        raise ValueError("体裁风格文件须保存在项目内的实际目录中。")
    return path


def _library(project_root):
    return _direct(Path(project_root).resolve(strict=True) / ".agents" / "skills")


def _history_directory(project_root):
    root = Path(project_root).resolve(strict=True)
    return _direct(root / "output" / ".course-style-history")


def _backup(project_root, style_id):
    return _direct(_history_directory(project_root) / f"{_style_id(style_id)}.json")


@contextmanager
def _edit_lock(project_root):
    with _STYLE_LOCK:
        history = _history_directory(project_root)
        history.mkdir(parents=True, exist_ok=True)
        with _direct(history / ".write.lock").open("a+b") as lock:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ValueError("另一个窗口正在保存体裁风格，请稍后重试。") from exc
            yield


def _read_bytes(path):
    with _direct(path).open("rb") as handle:
        data = handle.read(64 * 1024 + 1)
    if len(data) > 64 * 1024:
        raise ValueError(f"{path.name}超过风格文件的大小上限。")
    return data


def _read(path):
    return _read_bytes(path).decode("utf-8-sig")


def _split_skill(skill_md):
    lines = skill_md.splitlines(keepends=True)
    if lines and lines[0].rstrip("\r\n") == "---":
        end = next((n for n, line in enumerate(lines[1:], 1) if line.rstrip("\r\n") == "---"), None)
        if end is not None:
            frontmatter = yaml.safe_load("".join(lines[1:end]))
            if isinstance(frontmatter, dict):
                return frontmatter, "".join(lines[end + 1:])
    raise ValueError("SKILL.md 需要有效的 YAML 文件头。")


def _from_files(style_id, skill_md, theme):
    fields, body = _split_skill(skill_md)
    if fields.get("name") != style_id:
        raise ValueError("Skill 名称必须与目录名一致。")
    metadata = fields.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("SKILL.md 中的 metadata 必须是键值配置。")
    theme = _theme(theme)
    fingerprint = json.dumps([skill_md, theme], ensure_ascii=False, sort_keys=True).encode("utf-8")
    return {
        "id": style_id,
        "title": _text(metadata.get("short-description", style_id), "体裁风格标题", 64),
        "description": _text(fields.get("description"), "Skill 简介", 400),
        "instructions": _text(body, "体裁风格说明", 6000, multiline=True),
        "theme": theme,
        "skill_md": skill_md,
        "revision": hashlib.sha256(fingerprint).hexdigest(),
    }


def load_style(project_root, style_id):
    """Read one style by its Codex Skill name."""
    folder = _direct(_library(project_root) / _style_id(style_id))
    try:
        return _from_files(style_id, _read(folder / "SKILL.md"), json.loads(_read(folder / "style.json")))
    except FileNotFoundError as exc:
        raise ValueError(f"找不到体裁风格 {style_id}。") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"{style_id} 的 Skill 文件头无效。") from exc


def list_styles(project_root):
    """Show the built-in styles first, followed by valid styles added to the project."""
    library = _library(project_root)
    if not library.is_dir():
        return []
    ids = {entry.name for entry in library.iterdir() if entry.is_dir() and _STYLE_ID.fullmatch(entry.name)}
    styles = []
    for style_id in [name for name in _BUILTINS if name in ids] + sorted(ids - set(_BUILTINS)):
        try:
            styles.append(load_style(project_root, style_id))
        except (OSError, ValueError):
            continue
    return styles


def _skill_markdown(style, previous=None):
    fields = _split_skill(previous)[0] if previous is not None else {}
    metadata = {**fields.get("metadata", {}), "short-description": style["title"]}
    fields = {**fields, "name": style["id"], "description": style["description"], "metadata": metadata}
    yaml_text = yaml.safe_dump(fields, allow_unicode=True, sort_keys=False)
    return f"---\n{yaml_text}---\n\n{style['instructions']}\n"


def _draft_fields(value):
    return {"id": _style_id(value.get("id")), "title": _text(value.get("title"), "体裁风格标题", 64),
            "description": _text(value.get("description"), "Skill 简介", 400),
            "instructions": _text(value.get("instructions"), "体裁风格说明", 6000, multiline=True),
            "theme": _theme(value.get("theme"))}


def _fresh_id(project_root, proposed):
    library = _library(project_root)
    candidate = proposed
    number = 2
    while (library / candidate).exists() or (library / candidate).is_symlink():
        suffix = f"-{number}"
        candidate = proposed[:58 - len(suffix)].rstrip("-") + suffix
        number += 1
    return candidate


def draft_style(project_root, request, *, mode, base_id=None, engine="codex", model=None, cancel_check=None):
    """Ask the selected AI for an unsaved style proposal."""
    if mode not in _STYLE_MODES or (mode != "new" and base_id is None):
        raise ValueError("请选择新建、另存或修改。另存和修改需选一个原 Skill。")
    request = _text(request, "体裁风格要求", 5000, multiline=True)
    base = load_style(project_root, base_id) if mode != "new" else None
    action = {
        "new": "根据要求从空白设计风格。",
        "copy": "在原 Skill 基础上另存为风格，保留未要求改变的规则。",
        "edit": "修改原 Skill，沿用原 ID，保留未要求改变的规则。",
    }[mode]
    prompt = (
        "为 AI 笔记设计中文体裁风格 Skill。只返回符合 schema 的 JSON。"
        "id 以 course-style- 开头，余下由英文字母小写、数字和连字符组成。"
        "title 为简短中文名称，description 用一句话说明适用场景。"
        "instructions 用简短 Markdown 写明讲述单元内的展开深度、信息取舍与表达方式。"
        "按课程的原有顺序保留各讲述单元及证据引用，适配单元内穿插的定义、举例、对比和步骤。"
        "体裁风格用于详细笔记，导图关系与排列由应用中的思维结构选择控制。\n"
        "theme.layout 取 reading、compact 或 print，accent 是 #RRGGBB，"
        "font_size 取 10 到 24，line_height 取 1.2 到 2.2。\n"
        f"本次操作：{action}\n用户要求：\n{request}"
    )
    if base:
        source = {key: base[key] for key in _DRAFT_SCHEMA["properties"]}
        source["theme"] = {key: value for key, value in base["theme"].items() if key in _THEME_FIELDS}
        prompt += "\n原 Skill 内容：\n" + json.dumps(source, ensure_ascii=False, indent=2)
    if engine == "codex":
        data, _usage = run_codex(prompt, _DRAFT_SCHEMA, [], model=model, cancel_check=cancel_check)
    else:
        data, _usage = run_course_ai(prompt, _DRAFT_SCHEMA, [], engine=engine, model=model, cancel_check=cancel_check)
    if (not isinstance(data, dict) or data.keys() != _DRAFT_SCHEMA["properties"].keys()
            or not isinstance(data["theme"], dict) or data["theme"].keys() != _THEME_FIELDS):
        raise ValueError("AI 未返回可用的体裁风格草稿。")
    style = _draft_fields({**data, "id": base["id"]} if mode == "edit" else data)
    if mode == "edit" and "map_layout" in base["theme"]:
        style["theme"]["map_layout"] = base["theme"]["map_layout"]
    elif mode != "edit":
        style["id"] = _fresh_id(project_root, style["id"])
    previous = base["skill_md"] if base else None
    skill_md = _skill_markdown(style, previous if mode == "edit" else None)
    proposal = _from_files(style["id"], skill_md, style["theme"])
    return {**proposal, "mode": mode, "base_id": base["id"] if base else None,
            "base_revision": base["revision"] if base else None, "base_skill_md": previous,
            "base_theme": base["theme"] if base else None}


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _replace(path, data):
    with NamedTemporaryFile(prefix=".course-style-", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_changes(changes):
    paths = [_direct(path) for path in changes]
    before = {path: _read_bytes(path) if path.exists() else None for path in paths}
    written = []
    try:
        for path, value in changes.items():
            _replace(_direct(path), value)
            written.append(path)
    except (OSError, ValueError):
        for path in reversed(written):
            if before[path] is None:
                path.unlink()
            else:
                _replace(path, before[path])
        raise


def _package_files(folder, style):
    return {folder / "SKILL.md": style["skill_md"].encode("utf-8"),
            folder / "style.json": _json_bytes(style["theme"])}


def _snapshot(style):
    return _json_bytes({"skill_md": style["skill_md"], "theme": style["theme"]})


def save_style(project_root, draft):
    """Publish an approved draft, rejecting a name conflict or stale edit."""
    style = _draft_fields(draft)
    mode = draft.get("mode")
    if mode not in _STYLE_MODES:
        raise ValueError("体裁风格草稿缺少有效的保存方式。")
    with _edit_lock(project_root):
        folder = _direct(_library(project_root) / style["id"])
        previous = None
        if mode == "edit":
            if draft.get("base_id") != style["id"]:
                raise ValueError("修改 Skill 时必须沿用原名称。")
            previous = load_style(project_root, style["id"])
            if draft.get("base_revision") != previous["revision"]:
                raise ValueError("原 Skill 已有更新，请重新打开并生成草稿。")
        elif folder.exists():
            raise ValueError("已有同名风格，请另取名称后保存。")
        skill_md = _skill_markdown(style, previous["skill_md"] if previous else None)
        saved = _from_files(style["id"], skill_md, style["theme"])
        changes = _package_files(folder, saved)
        if previous:
            backup = _backup(project_root, style["id"])
            changes[backup] = _snapshot(previous)
        else:
            folder.mkdir(parents=True)
        try:
            _write_changes(changes)
        except (OSError, ValueError):
            if previous is None and not any(folder.iterdir()):
                folder.rmdir()
            raise
        return saved


def restore_style(project_root, style_id):
    """Restore the previous style revision and retain the replaced one."""
    with _edit_lock(project_root):
        current = load_style(project_root, style_id)
        path = _backup(project_root, style_id)
        try:
            data = json.loads(_read(path))
            previous = _from_files(style_id, data["skill_md"], data["theme"])
        except FileNotFoundError as exc:
            raise ValueError("这个 Skill 还没有可恢复的上一版。") from exc
        except (KeyError, TypeError, yaml.YAMLError) as exc:
            raise ValueError("上一版 Skill 的备份无效。") from exc
        folder = _direct(_library(project_root) / style_id)
        changes = _package_files(folder, previous)
        changes[path] = _snapshot(current)
        _write_changes(changes)
        return previous
