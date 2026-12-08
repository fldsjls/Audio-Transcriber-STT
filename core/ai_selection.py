"""Share one AI selection between the desktop controls and running jobs."""

from dataclasses import dataclass
import re


AI_NAMES = {"codex": "Codex", "claude": "Claude", "opencode": "OpenCode"}
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]*\Z")


def valid_model_id(engine, value):
    model, separator, variant = value.partition("#")
    return bool(
        _MODEL_ID.fullmatch(model)
        and (engine != "opencode" or "/" in model.strip("/"))
        and (not separator or (engine == "opencode" and _MODEL_ID.fullmatch(variant)))
    )


def model_arguments(engine, model):
    if not model:
        return []
    if not valid_model_id(engine, model):
        raise ValueError(f"{AI_NAMES[engine]} 模型 ID 格式无效。")
    return ["--model", model]


@dataclass(frozen=True, slots=True)
class AISelection:
    engine: str = "codex"
    model: str | None = None
    display_name: str | None = None
    supports_images: bool | None = None

    @property
    def label(self):
        return f"{AI_NAMES[self.engine]} · {self.display_name or self.model or '使用 CLI 配置'}"
