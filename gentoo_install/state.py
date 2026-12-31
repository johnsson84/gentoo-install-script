"""Persistent wizard state (JSON).

The installer runs on the Gentoo minimal live image and may be restarted
mid-flow, so state must survive a TUI restart for the duration of that boot.

Default location: ``/root/gentoo-install-state.json`` when ``/root`` is
writable (the live-image case, where the installer runs as root). When
``/root`` is not writable (e.g. development on a normal user account), fall
back to a hidden file alongside the script, so the same code runs unmodified
in development. Both can be overridden with ``--state`` or the
``GENTOO_INSTALL_STATE`` environment variable.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

STATE_VERSION = 1
STATE_FILENAME = "gentoo-install-state.json"
LOG_DIRNAME = "gentoo-install-logs"
ENV_STATE = "GENTOO_INSTALL_STATE"
ENV_LOG_DIR = "GENTOO_INSTALL_LOG_DIR"


def _root_writable() -> bool:
    root = Path("/root")
    try:
        return root.is_dir() and os.access(root, os.W_OK)
    except OSError:
        return False


def script_dir() -> Path:
    """Directory containing the ``gentoo_install`` package's parent (repo root)."""
    return Path(__file__).resolve().parent.parent


def default_state_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get(ENV_STATE)
    if env:
        return Path(env)
    if _root_writable():
        return Path("/root") / STATE_FILENAME
    return script_dir() / f".{STATE_FILENAME}"


def default_log_dir(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get(ENV_LOG_DIR)
    if env:
        return Path(env)
    if _root_writable():
        return Path("/root") / LOG_DIRNAME
    return script_dir() / "logs"


@dataclass
class State:
    """Wizard progress. ``current_index`` is the step to resume at."""

    current_index: int = 0
    completed: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)
    version: int = STATE_VERSION
    updated_at: str | None = None

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "current_index": self.current_index,
            "completed": list(self.completed),
            "data": dict(self.data),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: object) -> "State":
        """Build a State from decoded JSON, raising ValueError if malformed."""
        if not isinstance(payload, dict):
            raise ValueError("state payload is not an object")
        if payload.get("version") != STATE_VERSION:
            raise ValueError(f"unsupported state version: {payload.get('version')!r}")
        current_index = payload.get("current_index", 0)
        if not isinstance(current_index, int) or isinstance(current_index, bool) or current_index < 0:
            raise ValueError("current_index must be a non-negative int")
        completed = payload.get("completed", [])
        if not isinstance(completed, list) or not all(isinstance(c, str) for c in completed):
            raise ValueError("completed must be a list of strings")
        data = payload.get("data", {})
        if not isinstance(data, dict):
            raise ValueError("data must be an object")
        updated_at = payload.get("updated_at")
        if updated_at is not None and not isinstance(updated_at, str):
            raise ValueError("updated_at must be a string or null")
        return cls(
            current_index=current_index,
            completed=list(completed),
            data=dict(data),
            version=STATE_VERSION,
            updated_at=updated_at,
        )


def fresh_state() -> State:
    return State()


def load_state(path: str | Path) -> State:
    """Load state from ``path``.

    A missing file, unreadable file, invalid JSON, or malformed content all
    yield a fresh state instead of raising -- a corrupted state file must
    never prevent the installer from starting.
    """
    try:
        raw = Path(path).read_text(encoding="utf-8")
        return State.from_dict(json.loads(raw))
    except (OSError, ValueError):
        return fresh_state()


def save_state(state: State, path: str | Path) -> None:
    """Atomically write ``state`` as JSON to ``path`` (temp file + rename)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    state.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(json.dumps(state.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def has_progress(state: State) -> bool:
    """True when ``state`` records that an install has actually been started.

    A state file's mere existence is not enough: quitting at the overview
    saves a fresh (empty) state. Progress means a step was completed, the
    current step moved past the first one, or step data was recorded.
    """
    return bool(state.completed) or state.current_index > 0 or bool(state.data)


def clear_state_file(path: str | Path) -> bool:
    """Delete the saved state file only; return True if one was removed.

    Reset deliberately never touches the target system or logs -- it only
    removes this JSON file so the next run starts fresh.
    """
    try:
        Path(path).unlink()
    except FileNotFoundError:
        return False
    return True


def mark_completed(state: State, step_id: str) -> None:
    if step_id not in state.completed:
        state.completed.append(step_id)
