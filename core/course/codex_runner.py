"""Read the Codex model catalogue and run structured course requests."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import signal
import subprocess
import tempfile
from threading import Thread
import time

from core.summarizer import _resolve


TOKEN_KEYS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens")
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]*\Z")
STYLE_ID = re.compile(r"course-style-[a-z0-9][a-z0-9-]{0,50}\Z")


@dataclass(frozen=True, slots=True)
class CodexModel:
    id: str
    display_name: str
    input_modalities: tuple[str, ...] | None


def is_model_id(value):
    return isinstance(value, str) and _MODEL_NAME.fullmatch(value) is not None


def check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise InterruptedError("已取消课程笔记生成。")


def _stop_process(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=5)


class _CatalogueError(RuntimeError):
    def __init__(self, error):
        self.code = error.get("code")
        detail = str(error.get("message", "")).casefold()
        if self.code == -32601:
            message = "当前 Codex CLI 不支持模型列表查询，请更新后重试。"
        elif any(word in detail for word in ("unauthorized", "sign in", "login", "authentication", "401")):
            message = "Codex 登录状态不可用，请重新登录后刷新列表。"
        elif any(word in detail for word in ("network", "connect", "timeout", "timed out")):
            message = "无法连接 Codex 模型服务，请检查网络后刷新列表。"
        else:
            message = "Codex 暂时无法提供模型列表，请稍后刷新。"
        super().__init__(message)


def _catalogue_responses(stream, responses):
    try:
        for line in stream:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and "id" in message:
                responses.put(message)
    finally:
        responses.put(None)


def _query_catalogue(process, responses, deadline, cancel_check):
    request_id = 0

    def send(method, params=None, *, notify=False):
        nonlocal request_id
        check_cancel(cancel_check)
        message = {"method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            request_id += 1
            message["id"] = request_id
        try:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
        except OSError as error:
            raise RuntimeError("Codex 模型查询提前退出，请确认 CLI 支持 app-server。") from error
        if notify:
            return None
        while True:
            check_cancel(cancel_check)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Codex 模型查询超时，请检查网络后刷新。")
            try:
                reply = responses.get(timeout=min(0.15, remaining))
            except Empty:
                continue
            if reply is None:
                raise RuntimeError("Codex 模型查询提前退出，请确认 CLI 支持 app-server。")
            if reply.get("id") != request_id:
                continue
            if isinstance(reply.get("error"), dict):
                raise _CatalogueError(reply["error"])
            result = reply.get("result")
            if not isinstance(result, dict):
                raise RuntimeError("Codex 返回的模型查询结果格式无效。")
            return result

    send("initialize", {"clientInfo": {"name": "audio-transcriber-stt", "version": "1.0"}})
    send("initialized", notify=True)
    try:
        account = send("account/read", {"refreshToken": False})
    except _CatalogueError as error:
        if error.code != -32601:
            raise
    else:
        if account.get("requiresOpenaiAuth") and account.get("account") is None:
            raise RuntimeError("Codex CLI 尚未登录，请登录后刷新列表。")

    models = {}
    cursor = None
    seen = set()
    while True:
        page = send("model/list", {"includeHidden": False, "limit": 50, "cursor": cursor})
        entries = page.get("data")
        if not isinstance(entries, list):
            raise RuntimeError("Codex 返回的模型列表格式无效。")
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("hidden"):
                continue
            model = entry.get("model")
            if not is_model_id(model):
                continue
            name = entry.get("displayName")
            name = " ".join(name.split()) if isinstance(name, str) else ""
            modalities = entry.get("inputModalities")
            if isinstance(modalities, list):
                modalities = tuple(value for value in modalities if isinstance(value, str))
                if "text" not in modalities:
                    continue
            else:
                modalities = None
            models.setdefault(model, CodexModel(model, name or model, modalities))
        cursor = page.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise RuntimeError("Codex 返回的模型列表分页无效。")
        seen.add(cursor)
    if not models:
        raise RuntimeError("Codex 暂无可选的文字模型。可沿用 CLI 配置或手动输入。")
    return list(models.values())


def list_codex_models(*, cancel_check=None, timeout=15):
    """Read visible models without opening a Codex thread or sending lesson data."""
    check_cancel(cancel_check)
    executable = _resolve("codex")
    if not executable:
        raise RuntimeError("找不到 Codex CLI。请安装后刷新模型列表。")

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="course-models-", ignore_cleanup_errors=True) as working:
        try:
            process = subprocess.Popen(
                [executable, "app-server", "--listen", "stdio://"],
                cwd=working, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                encoding="utf-8", errors="replace", creationflags=flags, start_new_session=os.name != "nt",
            )
        except OSError as error:
            raise RuntimeError("无法启动 Codex CLI 的模型查询。请检查安装后刷新。") from error
        with process:
            responses = Queue()
            reader = Thread(target=_catalogue_responses, args=(process.stdout, responses), daemon=True)
            reader.start()
            try:
                return _query_catalogue(process, responses, time.monotonic() + timeout, cancel_check)
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass
                finally:
                    if process.poll() is None:
                        # EOF normally shuts down app-server. Bound that wait so
                        # cancellation also stops a child behind a Windows shim.
                        try:
                            process.wait(timeout=0.5)
                        except subprocess.TimeoutExpired:
                            _stop_process(process)
                    reader.join(timeout=0.5)


def _wait(process, cancel_check, timeout, *, provider="Codex"):
    deadline = time.monotonic() + timeout
    try:
        while process.poll() is None:
            check_cancel(cancel_check)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{provider} 超过 {timeout:g} 秒仍未返回。")
            try:
                process.wait(timeout=min(remaining, 0.25))
            except subprocess.TimeoutExpired:
                pass
    finally:
        _stop_process(process)
    check_cancel(cancel_check)


def _read_events(path):
    usage = {}
    errors = []
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "turn.completed":
                data = event.get("usage")
                if isinstance(data, dict):
                    for key in TOKEN_KEYS:
                        if type(data.get(key)) is int:
                            usage[key] = usage.get(key, 0) + data[key]
            elif kind in {"error", "turn.failed"}:
                error = event.get("error") or event.get("message")
                if isinstance(error, dict):
                    error = error.get("message")
                if isinstance(error, str) and error.strip():
                    errors.append(error.strip())
    return usage, errors[-1] if errors else ""


def _failure_detail(detail, model):
    text = detail.casefold()
    inaccessible = ("model_not_found", "not supported", "not available", "does not exist")
    if "model" in text and any(term in text for term in inaccessible):
        return f"Codex 无法使用{model or '当前默认模型'}。请在主界面选择账号支持的模型后重试。\n{detail}"
    return f"Codex 生成失败。\n{detail}" if detail else "Codex 生成失败。请检查登录状态后重试。"


def _with_style_skill(working, prompt, skill):
    skill_id = skill["id"]
    if not STYLE_ID.fullmatch(skill_id):
        raise ValueError("课程风格 Skill 编号无效。")
    folder = working / ".agents" / "skills" / skill_id
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(skill["skill_md"], encoding="utf-8")
    # Keep the chosen rules in the request as well as the native skill folder.
    # The final JSON contract remains authoritative in noninteractive CLI runs.
    return (f"显式调用 ${skill_id} 撰写课程文档。应用以下 Skill 的写作规则，"
            "并按随后要求的证据规则及 JSON 结构输出。\n"
            f"{skill['instructions']}\n\n{prompt}")


def run_codex(prompt, schema, images, *, model=None, cancel_check=None, timeout=600, skill=None):
    """Return (structured response, observed token usage)."""
    check_cancel(cancel_check)
    model = (model or "").strip()
    if model and not is_model_id(model):
        raise ValueError("请填写 Codex 支持的模型 ID。")
    executable = _resolve("codex")
    if not executable:
        raise RuntimeError("找不到 Codex CLI。请安装并登录 Codex 后重试。")

    with tempfile.TemporaryDirectory(prefix="course-codex-", ignore_cleanup_errors=True) as directory:
        working = Path(directory)
        if skill is not None:
            prompt = _with_style_skill(working, prompt, skill)
        schema_path = working / "schema.json"
        schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        prompt_path = working / "prompt.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        result_path = working / "result.json"
        stdout_path = working / "events.jsonl"
        stderr_path = working / "stderr.txt"
        args = [
            executable, "exec", "--skip-git-repo-check", "--sandbox", "read-only",
            "--ephemeral", "--json", "--color", "never",
        ]
        if model:
            args += ["--model", model]
        if images:
            image_names = []
            for index, image in enumerate(images, 1):
                check_cancel(cancel_check)
                name = f"image-{index}.png"
                shutil.copyfile(image, working / name)
                image_names.append(name)
            args += ["--image", ",".join(image_names)]
        # All filename arguments are generated basenames. The source paths are
        # never argument text for a Windows npm .cmd wrapper.
        args += ["--output-schema", schema_path.name, "--output-last-message", result_path.name, "-"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with prompt_path.open("rb") as source, stdout_path.open("wb") as output, stderr_path.open("wb") as error:
            with subprocess.Popen(
                args, cwd=working, stdin=source, stdout=output, stderr=error,
                creationflags=flags, start_new_session=os.name != "nt",
            ) as process:
                _wait(process, cancel_check, timeout)
        usage, event_error = _read_events(stdout_path)
        if process.returncode or not result_path.is_file():
            stderr = stderr_path.read_text(encoding="utf-8", errors="replace").strip()
            detail = (event_error or stderr)[-1200:]
            raise RuntimeError(_failure_detail(detail, model))
        try:
            return json.loads(result_path.read_text(encoding="utf-8-sig")), usage
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise RuntimeError("Codex 返回的结构化结果无法读取。") from error
