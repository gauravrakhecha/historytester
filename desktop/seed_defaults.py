"""Seed built-in strategy, indicator, and Pine examples into an empty user folder.

Uses the existing in-package templates. Does not overwrite user files.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def _dir_is_empty(path: Path) -> bool:
    if not path.exists():
        return True
    return not any(path.iterdir())


def seed_if_empty(userdata: Path, app_root: Path) -> None:
    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))

    strategies = userdata / "strategies"
    presets = userdata / "indicator_presets"
    pine_scripts = userdata / "pine_scripts"
    strategies.mkdir(parents=True, exist_ok=True)
    presets.mkdir(parents=True, exist_ok=True)
    pine_scripts.mkdir(parents=True, exist_ok=True)

    if _dir_is_empty(strategies):
        from quantdesk.strategy.templates import STARTER_TEMPLATES

        for name, cfg in STARTER_TEMPLATES.items():
            safe = name.replace("/", "-")
            (strategies / f"{safe}.json").write_text(
                json.dumps(cfg, indent=4), encoding="utf-8"
            )

    if _dir_is_empty(presets):
        from quantdesk.strategy.templates import STARTER_TEMPLATES

        golden = STARTER_TEMPLATES["Golden Cross"]["indicators"]
        (presets / "Golden Cross EMAs.json").write_text(
            json.dumps({"indicators": golden}, indent=4), encoding="utf-8"
        )
        rsi = STARTER_TEMPLATES["RSI Oversold Bounce"]["indicators"]
        (presets / "RSI 14.json").write_text(
            json.dumps({"indicators": rsi}, indent=4), encoding="utf-8"
        )

    if _dir_is_empty(pine_scripts):
        from quantdesk.strategy.pine.examples import EXAMPLE_SCRIPTS, get_example
        from quantdesk.strategy.pine.store import save_script

        for name in EXAMPLE_SCRIPTS:
            save_script(name, get_example(name))
