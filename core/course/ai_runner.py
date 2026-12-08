"""Run structured course requests using the selected AI CLI."""

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from core.ai_selection import model_arguments, valid_model_id
from core.summarizer import _resolve
from .codex_runner import TOKEN_KEYS, _wait, check_cancel, is_model_id, run_codex


_PROVIDERS = {"claude": "Claude", "opencode": "OpenCode"}
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif"}
_OPENCODE_AGENT = "audio-transcriber-notes"
OPENCODE_IMAGE_LIMIT = 10 * 1024 * 1024
_CODE_FENCE = re.compile(r"\A```(?:json)?\s*\n(.*?)\n\s*```\Z", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True, slots=True)
class OpenCodeModel:
    id: str
    display_name: str
    input_modalities: tuple[str, ...] | None


def is_opencode_model_id(value):
    return isinstance(value, str) and valid_model_id("opencode", value)


def _executable(engine):
    executable = _resolve(engine)
    name = _PROVIDERS[engine]
    if not executable:
        raise RuntimeError(f"找不到 {name} CLI。请检查安装与登录状态后重试。")
    if engine == "claude" and os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat"}:
        # Pass the schema as one native argument. cmd.exe can reinterpret its
        # quotation marks when running an npm shim on Windows.
        package = Path(executable).parent / "node_modules" / "@anthropic-ai" / "claude-code"
        native = package / "bin" / "claude.exe"
        if native.is_file():
            return [str(native)]
        script = package / "cli.js"
        if script.is_file() and (node := shutil.which("node.exe")):
            return [node, str(script)]
        raise RuntimeError("无法识别 Claude npm 启动脚本。请使用原生 Claude CLI 后重试。")
    return [executable]


def _invoke(args, working, prompt, provider, cancel_check, timeout):
    check_cancel(cancel_check)
    source_path = working / "prompt.txt"
    output_path = working / "events.jsonl"
    stderr_path = working / "stderr.txt"
    source_path.write_text(prompt, encoding="utf-8", newline="\n")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with source_path.open("rb") as source, output_path.open("wb") as output, stderr_path.open("wb") as error:
        try:
            process = subprocess.Popen(
                args, cwd=working, stdin=source, stdout=output, stderr=error,
                creationflags=flags, start_new_session=os.name != "nt",
            )
        except OSError as exc:
            raise RuntimeError(f"无法启动 {provider} CLI。请检查安装后重试。") from exc
        with process:
            _wait(process, cancel_check, timeout, provider=provider)
    return (process.returncode, output_path.read_text(encoding="utf-8-sig", errors="replace"),
            stderr_path.read_text(encoding="utf-8-sig", errors="replace").strip())


def _events(output):
    for line in output.split("\n"):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            yield event


def _error_text(value):
    if isinstance(value, dict):
        value = value.get("message") or value.get("error") or value.get("data") or value.get("name")
        if isinstance(value, dict):
            value = value.get("message") or value.get("error")
    if isinstance(value, list):
        value = "\n".join(item for item in value if isinstance(item, str))
    return value.strip() if isinstance(value, str) else ""


def _failure(provider, detail):
    if detail:
        return RuntimeError(f"{provider} 调用失败。\n{detail[-1200:]}")
    return RuntimeError(f"{provider} 调用失败。请检查 CLI 版本与登录状态后重试。")


def _token_usage(data, names):
    if not isinstance(data, dict):
        return {}
    return {name: data[key] for name, key in zip(TOKEN_KEYS, names)
            if type(data.get(key)) is int and data[key] >= 0}


def _claude_request(prompt, images, cancel_check):
    content = [{"type": "text", "text": prompt}]
    for image in map(Path, images):
        check_cancel(cancel_check)
        media_type = _IMAGE_TYPES.get(image.suffix.lower())
        if not media_type:
            raise ValueError(f"Claude 无法附加此格式的截图：{image.name}")
        encoded = base64.b64encode(image.read_bytes()).decode("ascii")
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": media_type, "data": encoded,
        }})
    return json.dumps({"type": "user", "session_id": "", "parent_tool_use_id": None,
                       "message": {"role": "user", "content": content}}, ensure_ascii=False) + "\n"


def _claude_result(returncode, output, stderr):
    response = None
    observed = None
    for event in _events(output):
        if event.get("type") == "assistant" and isinstance(event.get("message"), dict):
            model = event["message"].get("model")
            if is_model_id(model) and model != "synthetic":
                observed = model
        elif event.get("type") == "result":
            response = event
    response = response or {}
    if returncode or response.get("is_error") or response.get("subtype") not in (None, "success"):
        detail = _error_text(response.get("errors") or response.get("result") or response.get("error"))
        raise _failure("Claude", detail or stderr)
    result = response.get("structured_output")
    if not isinstance(result, dict):
        raise _failure("Claude", stderr or "未返回有效的结构化笔记结果。")
    usage = _token_usage(response.get("usage"), (
        "input_tokens", "output_tokens", "cache_read_input_tokens", "reasoning_output_tokens",
    ))
    model_usage = response.get("modelUsage")
    if not observed and isinstance(model_usage, dict) and len(model_usage) == 1:
        observed = next(iter(model_usage))
        if not is_model_id(observed):
            observed = None
    if observed:
        usage["model"] = observed
    return result, usage


def _run_claude(executable, working, prompt, schema, images, model, cancel_check, timeout):
    settings = working / "mcp.json"
    settings.write_text('{"mcpServers":{}}', encoding="utf-8")
    args = [*executable, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--safe-mode", "--no-session-persistence", "--tools", "", "--disallowedTools", "mcp__*",
            "--strict-mcp-config", "--mcp-config", settings.name,
            "--json-schema", json.dumps(schema, ensure_ascii=True, separators=(",", ":"))]
    args.extend(model_arguments("claude", model))
    request = _claude_request(prompt, images, cancel_check)
    return _claude_result(*_invoke(args, working, request, "Claude", cancel_check, timeout))


def _opencode_model(entry):
    if not isinstance(entry, dict) or entry.get("enabled") is False:
        return None
    provider, name = entry.get("providerID"), entry.get("id")
    if not is_model_id(provider) or not is_model_id(name):
        return None
    model = f"{provider}/{name}"
    label = entry.get("name")
    capabilities = entry.get("capabilities")
    formats = capabilities.get("input") if isinstance(capabilities, dict) else None
    if isinstance(formats, list):
        formats = tuple(dict.fromkeys("image" if item.startswith("image/") else item
                                      for item in formats if isinstance(item, str)))
    else:
        formats = None
    return OpenCodeModel(model, label.strip() if isinstance(label, str) and label.strip() else model, formats)


def _opencode_api(executable, working, operation, cancel_check, timeout):
    args = [*executable, "--standalone", "api", operation]
    code, output, stderr = _invoke(args, working, "", "OpenCode", cancel_check, timeout)
    if code:
        raise _failure("OpenCode", stderr or "无法查询模型，请确认使用支持模型 API 的 OpenCode V2 CLI。")
    try:
        response = json.loads(output)
        if not isinstance(response, dict) or not ("location" in response or "data" in response):
            raise ValueError
        return response.get("data")
    except (ValueError, RecursionError) as exc:
        raise RuntimeError("OpenCode 返回的模型查询结果无效。") from exc


def _read_opencode_models(executable, working, cancel_check, timeout):
    catalogue = _opencode_api(executable, working, "model.list", cancel_check, timeout)
    if not isinstance(catalogue, list):
        raise RuntimeError("OpenCode 返回的模型列表格式无效。")
    models = {}
    for entry in catalogue:
        model = _opencode_model(entry)
        if model and (model.input_modalities is None or "text" in model.input_modalities):
            models.setdefault(model.id, model)
    return list(models.values())


def list_opencode_models(*, cancel_check=None, timeout=15):
    check_cancel(cancel_check)
    with tempfile.TemporaryDirectory(prefix="course-opencode-", ignore_cleanup_errors=True) as directory:
        return _read_opencode_models(_executable("opencode"), Path(directory), cancel_check, timeout)


def opencode_default_model(*, cancel_check=None, timeout=15):
    check_cancel(cancel_check)
    with tempfile.TemporaryDirectory(prefix="course-opencode-", ignore_cleanup_errors=True) as directory:
        return _opencode_model(_opencode_api(_executable("opencode"), Path(directory),
                                             "model.default", cancel_check, timeout))


def _opencode_image_model(executable, working, model, cancel_check, timeout):
    try:
        if model:
            base = model.partition("#")[0]
            catalogue = _read_opencode_models(executable, working, cancel_check, timeout)
            effective = next((entry for entry in catalogue if entry.id == base), None)
        else:
            effective = _opencode_model(_opencode_api(executable, working, "model.default", cancel_check, timeout))
    except (RuntimeError, TimeoutError) as error:
        raise RuntimeError(f"无法确认 OpenCode 模型支持图片。请在主界面选择支持图片的模型后重试。\n{error}") from error
    if not effective or not effective.input_modalities or "image" not in effective.input_modalities:
        raise RuntimeError("无法确认 OpenCode 模型支持图片。请在主界面选择支持图片的模型，或取消选图。")
    return model or effective.id


def _opencode_result(returncode, output, stderr, model):
    messages = {}
    seen = set()
    usage = {}
    observed = None
    errors = []
    for event in _events(output):
        kind = event.get("type")
        if kind == "error":
            errors.append(_error_text(event.get("error") or event.get("message")))
        part = event.get("part")
        if not isinstance(part, dict):
            continue
        part_id, stamp = part.get("id"), event.get("timestamp")
        if isinstance(part_id, str) and type(stamp) in (str, int, float):
            key = (str(kind), part_id, stamp, str(part.get("text", "")))
            if key in seen:
                continue
            seen.add(key)
        if kind == "text" and isinstance(part.get("text"), str):
            message_id = part.get("messageID")
            messages.setdefault(message_id if isinstance(message_id, str) else "", []).append(part["text"])
        elif kind == "step_finish":
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                values = _token_usage(tokens, ("input", "output", "cached_input", "reasoning"))
                cache = tokens.get("cache")
                if isinstance(cache, dict) and type(cache.get("read")) is int and cache["read"] >= 0:
                    values["cached_input_tokens"] = cache["read"]
                for key, value in values.items():
                    usage[key] = usage.get(key, 0) + value
            model_info = part.get("model")
            identified = _opencode_model(model_info) if isinstance(model_info, dict) else None
            if identified:
                observed = identified.id
            elif is_opencode_model_id(model_info):
                observed = model_info
    if returncode or errors:
        raise _failure("OpenCode", next((item for item in reversed(errors) if item), stderr))
    content = "".join(next(reversed(messages.values()), ())).strip()
    if fence := _CODE_FENCE.fullmatch(content):
        content = fence[1]
    try:
        result = json.loads(content)
        if not isinstance(result, dict):
            raise ValueError
    except (ValueError, RecursionError) as exc:
        raise _failure("OpenCode", stderr or "未返回有效的结构化笔记结果。") from exc
    if observed or model:
        usage["model"] = observed or model
    return result, usage


def _run_opencode(executable, working, prompt, schema, images, model, cancel_check, timeout):
    (working / "opencode.json").write_text('{"share":"disabled"}', encoding="utf-8")
    agent = working / ".opencode" / "agents" / f"{_OPENCODE_AGENT}.md"
    agent.parent.mkdir(parents=True)
    agent.write_text(
        '---\ndescription: Produces structured notes from supplied course evidence\nmode: primary\n'
        'permissions:\n  - action: "*"\n    resource: "*"\n    effect: deny\n---\n'
        'Read the evidence attached to the request and return the requested JSON.\n',
        encoding="utf-8",
    )
    args = [*executable, "--standalone", "run", "--format", "json", "--archived", "--agent", _OPENCODE_AGENT]
    if images:
        model = _opencode_image_model(executable, working, model, cancel_check, min(timeout, 15))
        for index, image in enumerate(map(Path, images), 1):
            check_cancel(cancel_check)
            suffix = image.suffix.lower()
            if suffix not in _IMAGE_TYPES:
                raise ValueError(f"OpenCode 无法附加此格式的截图：{image.name}")
            if image.stat().st_size > OPENCODE_IMAGE_LIMIT:
                raise ValueError(f"截图 {image.name} 超过 OpenCode 单张 10 MiB 限制。请替换裁图或取消选中。")
            name = f"image-{index}{suffix}"
            shutil.copyfile(image, working / name)
            args.extend(("--file", name))
    args.extend(model_arguments("opencode", model))
    request = (f"{prompt}\n\n只返回一个符合以下 JSON Schema 的 JSON 对象。\n"
               + json.dumps(schema, ensure_ascii=False))
    return _opencode_result(*_invoke(args, working, request, "OpenCode", cancel_check, timeout), model)


def run_course_ai(prompt, schema, images, *, engine="codex", model=None, cancel_check=None, timeout=600, skill=None):
    """Return the structured response and reported metadata for a course request."""
    if engine == "codex":
        return run_codex(prompt, schema, images, model=model, cancel_check=cancel_check, timeout=timeout, skill=skill)
    check_cancel(cancel_check)
    if engine not in _PROVIDERS:
        raise ValueError("请选择主界面支持的 AI 引擎。")
    model = (model or "").strip()
    if model and not valid_model_id(engine, model):
        raise ValueError(f"请在主界面选择有效的 {_PROVIDERS[engine]} 模型 ID。")
    executable = _executable(engine)
    if skill is not None:
        prompt = f"请按以下体裁规则整理课程材料，并遵循请求中的证据规则。\n{skill['instructions']}\n\n{prompt}"
    run = _run_claude if engine == "claude" else _run_opencode
    with tempfile.TemporaryDirectory(prefix=f"course-{engine}-", ignore_cleanup_errors=True) as directory:
        return run(executable, Path(directory), prompt, schema, images, model, cancel_check, timeout)
