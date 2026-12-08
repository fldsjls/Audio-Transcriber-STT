"""Store the main window's display preferences in the user's configuration directory."""

import json
import os
import sys
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class FoldState:
    local_transcription: bool = True
    network_transcription: bool = False
    connection: bool = True
    download_advanced: bool = False
    source_mode: str = "URL"


def _state_path() -> Path:
    if sys.platform == "win32":
        directory = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        directory = Path.home() / "Library" / "Application Support"
    else:
        directory = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return directory / "AudioTranscriberSTT" / "ui-state.json"


def _normalize(state: FoldState) -> FoldState:
    if state.source_mode not in ("Local", "URL"):
        state = replace(state, source_mode="URL")
    if state.connection and state.network_transcription:
        return replace(state, network_transcription=False)
    return state


def load_fold_state(path: Path | None = None) -> FoldState:
    path = _state_path() if path is None else path
    defaults = FoldState()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults
    if not isinstance(data, dict):
        return defaults
    values = {name: data.get(name, default) for name, default in asdict(defaults).items()
              if name != "source_mode"}
    if not all(isinstance(value, bool) for value in values.values()):
        return defaults
    return _normalize(FoldState(**values, source_mode=data.get("source_mode", defaults.source_mode)))


def save_fold_state(state: FoldState, path: Path | None = None) -> None:
    path = _state_path() if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=".ui-state-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(asdict(_normalize(state)), stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
