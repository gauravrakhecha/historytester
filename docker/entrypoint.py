"""Prepare the QuantDesk userdata volume, then exec the container command.

The Streamlit app and ``quantdesk/`` package are unchanged. Paths that
``quantdesk.config`` already reads from the environment are pointed at
``/app/userdata``. Paths that are still hard-coded under the app root are
symlinked into the same volume so one mount keeps every write.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_ROOT = Path("/app")
DOCKER_DIR = Path(__file__).resolve().parent
USERDATA = Path(os.environ.get("QUANTDESK_USERDATA", "/app/userdata"))
if str(DOCKER_DIR) not in sys.path:
    sys.path.insert(0, str(DOCKER_DIR))
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# Hard-coded under ROOT_DIR in quantdesk/config.py, master_list.py, and
# save_local_dotenv(). Symlink each one into the mounted volume.
LINKED_DIRS = (
    "data",
    "datalake",
    "strategies",
    "indicator_presets",
    "pine_scripts",
    "plots",
    ".workflow",
    ".master_cache",
)
LINKED_FILES = (".env", "quantdesk_data.db")


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _migrate_dir(src: Path, dst: Path) -> None:
    if not src.exists() or src.is_symlink():
        return
    if src.is_dir():
        for child in src.iterdir():
            target = dst / child.name
            if not target.exists():
                shutil.move(str(child), str(target))
        try:
            src.rmdir()
        except OSError:
            shutil.rmtree(src)
    elif src.is_file() and not dst.exists():
        shutil.move(str(src), str(dst))
        return


def _link_dir(name: str) -> None:
    src = APP_ROOT / name
    dst = USERDATA / name
    _ensure_dir(dst)
    _migrate_dir(src, dst)
    if src.is_symlink() or src.exists():
        if src.is_symlink() and src.resolve() == dst.resolve():
            return
        if src.is_dir() and not src.is_symlink():
            shutil.rmtree(src)
        else:
            src.unlink()
    src.symlink_to(dst, target_is_directory=True)


def _link_file(name: str) -> None:
    src = APP_ROOT / name
    dst = USERDATA / name
    if src.exists() and not src.is_symlink() and src.is_file() and not dst.exists():
        shutil.move(str(src), str(dst))
    if src.is_symlink() or src.exists():
        if src.is_symlink() and dst.exists() and src.resolve() == dst.resolve():
            return
        if src.is_dir() and not src.is_symlink():
            shutil.rmtree(src)
        else:
            src.unlink()
    src.symlink_to(dst)


def prepare_userdata() -> None:
    _ensure_dir(USERDATA)
    for name in LINKED_DIRS:
        _link_dir(name)
    env_path = USERDATA / ".env"
    if not env_path.exists():
        env_path.write_text("", encoding="utf-8")
    for name in LINKED_FILES:
        _link_file(name)

    os.environ.setdefault("QUANTDESK_DATA_DIR", str(USERDATA / "data"))
    os.environ.setdefault("QUANTDESK_DATALAKE_DIR", str(USERDATA / "datalake"))
    os.environ.setdefault("MODULAR_DB_FILE", str(USERDATA / "quantdesk_data.db"))

    from seed_defaults import seed_if_empty

    seed_if_empty(USERDATA)


def main() -> None:
    prepare_userdata()
    if len(sys.argv) < 2:
        raise SystemExit("entrypoint: missing command")
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
