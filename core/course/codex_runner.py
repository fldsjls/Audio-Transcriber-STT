"""Run and monitor a single structured Codex course request."""

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

from core.summarizer import _resolve


TOKEN_KEYS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens")
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]*\Z")
STYLE_ID = re.compile(r"course-style-[a-z0-9][a-z0-9-]{0,50}\Z")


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


def _wait(process, cancel_check, timeout):
    deadline = time.monotonic() + timeout
    try:
        while process.poll() is None:
            check_cancel(cancel_check)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Codex 超过 {timeout:g} 秒仍未返回。")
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
        return f"Codex 无法使用{model or '当前默认模型'}。请在课程窗口填写账号支持的模型后重试。\n{detail}"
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
    if model and not _MODEL_NAME.fullmatch(model):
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
