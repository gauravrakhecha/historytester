"""Local persistence for user Pine scripts. Files live in a gitignored directory."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from quantdesk import config as _cfg
from quantdesk.strategy.pine.engine import inspect_script


def _safe_path(name: str) -> Path:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Script name must be a non-empty string.")
    if "/" in name or "\\" in name or ".." in name or "\x00" in name:
        raise ValueError(f"Invalid script name: {name!r}")
    fname = name if name.endswith(".json") else f"{name}.json"
    base = Path(_cfg.PINE_SCRIPTS_DIR).resolve()
    base.mkdir(parents=True, exist_ok=True)
    target = (base / fname).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise ValueError(f"Script path escapes base directory: {name!r}") from None
    if target == base:
        raise ValueError("Script path must point to a file inside the scripts directory.")
    return target


def list_scripts() -> List[str]:
    base = Path(_cfg.PINE_SCRIPTS_DIR)
    if not base.exists():
        return []
    return sorted(p.stem for p in base.glob("*.json"))


def load_script(name: str) -> dict:
    path = _safe_path(name)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or "script" not in data:
        raise ValueError(f"Saved script {name!r} is malformed.")
    return data


def save_script(name: str, script: str) -> str:
    info = inspect_script(script)
    if not info.ok:
        raise ValueError(info.errors[0] if info.errors else "Script failed validation.")
    path = _safe_path(name)
    payload = {
        "name": name[:-5] if name.endswith(".json") else name,
        "script": script,
        "title": info.title,
        "overlay": info.overlay,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return path.stem


def delete_script(name: str) -> None:
    path = _safe_path(name)
    if path.exists():
        path.unlink()
