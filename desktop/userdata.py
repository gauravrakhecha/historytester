"""Keep QuantDesk writes outside the install folder without changing app code.

``quantdesk.config`` still points strategies, presets, Pine scripts, plots,
logs, ``.env``, and the master-contract cache at the install directory
(``ROOT_DIR``). Docker solves this with symlinks into a volume. On Windows the
launcher does the same with directory junctions (no admin) and file hard links
or a short copy/sync fallback when a link cannot be created.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

LINKED_DIRS = (
    "data",
    "datalake",
    "strategies",
    "indicator_presets",
    "pine_scripts",
    "plots",
    ".workflow",
    ".master_cache",
    "services",
)
LINKED_FILES = (".env", "quantdesk_data.db")

FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def default_userdata_dir() -> Path:
    override = os.environ.get("QUANTDESK_USERDATA")
    if override:
        return Path(override)
    saved = _saved_userdata_path()
    if saved is not None:
        return saved
    return Path.home() / "Documents" / "QuantDesk"


def fallback_userdata_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "QuantDesk" / "data"


def runtime_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    path = Path(local) / "QuantDesk" / "runtime"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _saved_userdata_path() -> Path | None:
    marker = runtime_dir() / "userdata-path.txt"
    if not marker.is_file():
        return None
    text = marker.read_text(encoding="utf-8").strip()
    return Path(text) if text else None


def save_userdata_path(path: Path) -> None:
    (runtime_dir() / "userdata-path.txt").write_text(str(path), encoding="utf-8")


def is_link(path: Path) -> bool:
    if not path.exists() and not path.is_symlink():
        return False
    if path.is_symlink():
        return True
    if os.name != "nt":
        return False
    try:
        import ctypes

        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        return attrs != -1 and bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)
    except Exception:
        return False


def _migrate_dir(src: Path, dst: Path) -> None:
    if not src.exists() or is_link(src):
        return
    dst.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        for child in src.iterdir():
            target = dst / child.name
            if not target.exists():
                shutil.move(str(child), str(target))
        try:
            src.rmdir()
        except OSError:
            shutil.rmtree(src, ignore_errors=True)


def _migrate_file(src: Path, dst: Path) -> None:
    if src.exists() and not is_link(src) and src.is_file() and not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))


def _remove_link_or_empty(path: Path) -> None:
    if not path.exists() and not path.is_symlink() and not is_link(path):
        return
    if is_link(path) or path.is_symlink():
        if path.is_dir() and not path.is_symlink():
            # Junctions look like directories; rmdir removes the link only.
            try:
                path.rmdir()
                return
            except OSError:
                pass
        try:
            path.unlink()
        except OSError:
            if path.is_dir():
                path.rmdir()
        return
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def _create_dir_link(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink() or is_link(link):
        if is_link(link) or link.is_symlink():
            try:
                if link.resolve() == target.resolve():
                    return
            except OSError:
                pass
        _remove_link_or_empty(link)
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            return
        except OSError:
            os.symlink(str(target), str(link), target_is_directory=True)
            return
    os.symlink(str(target), str(link), target_is_directory=True)


def _create_file_link(link: Path, target: Path) -> bool:
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_text("", encoding="utf-8")
    if link.exists() or link.is_symlink() or is_link(link):
        try:
            if link.exists() and target.exists() and os.path.samefile(link, target):
                return True
        except OSError:
            pass
        if is_link(link) or link.is_symlink():
            _remove_link_or_empty(link)
        elif link.is_file():
            if not target.exists() or target.stat().st_size == 0:
                shutil.copy2(link, target)
            link.unlink()
    try:
        os.link(str(target), str(link))
        return True
    except OSError:
        pass
    try:
        os.symlink(str(target), str(link))
        return True
    except OSError:
        shutil.copy2(target, link)
        return False


def unlink_install_paths(app_root: Path) -> None:
    """Remove junctions/links in the install folder without deleting user data."""
    for name in LINKED_DIRS + LINKED_FILES:
        path = app_root / name
        if is_link(path) or path.is_symlink():
            _remove_link_or_empty(path)
        wal = app_root / "quantdesk_data.db-wal"
        shm = app_root / "quantdesk_data.db-shm"
        for extra in (wal, shm):
            if extra.exists() and not is_link(extra):
                # WAL belongs next to MODULAR_DB_FILE in userdata; leftover copies
                # in the install dir are safe to drop after the server stops.
                try:
                    extra.unlink()
                except OSError:
                    pass


def _try_prepare(app_root: Path, userdata: Path) -> None:
    userdata.mkdir(parents=True, exist_ok=True)
    for name in LINKED_DIRS:
        src = app_root / name
        dst = userdata / name
        dst.mkdir(parents=True, exist_ok=True)
        _migrate_dir(src, dst)
        _create_dir_link(src, dst)
    env_path = userdata / ".env"
    if not env_path.exists():
        env_path.write_text("", encoding="utf-8")
    for name in LINKED_FILES:
        src = app_root / name
        dst = userdata / name
        _migrate_file(src, dst)
        _create_file_link(src, dst)


def prepare_userdata(app_root: Path) -> Path:
    preferred = default_userdata_dir()
    try:
        _try_prepare(app_root, preferred)
        save_userdata_path(preferred)
        userdata = preferred
    except OSError:
        fallback = fallback_userdata_dir()
        if preferred.resolve() == fallback.resolve():
            raise
        unlink_install_paths(app_root)
        _try_prepare(app_root, fallback)
        save_userdata_path(fallback)
        userdata = fallback

    os.environ["QUANTDESK_USERDATA"] = str(userdata)
    os.environ["QUANTDESK_DATA_DIR"] = str(userdata / "data")
    os.environ["QUANTDESK_DATALAKE_DIR"] = str(userdata / "datalake")
    os.environ["MODULAR_DB_FILE"] = str(userdata / "quantdesk_data.db")
    os.environ.setdefault("STREAMLIT_BROWSER_GATHER_USAGE_STATS", "false")
    os.environ.setdefault("STREAMLIT_SERVER_HEADLESS", "true")

    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))
    desktop_dir = Path(__file__).resolve().parent
    if str(desktop_dir) not in sys.path:
        sys.path.insert(0, str(desktop_dir))
    from seed_defaults import seed_if_empty

    seed_if_empty(userdata, app_root)
    return userdata


def sync_copied_files(app_root: Path, userdata: Path) -> None:
    """If .env could not be linked, copy newer bytes both ways."""
    for name in LINKED_FILES:
        src = app_root / name
        dst = userdata / name
        if not src.exists() or not dst.exists():
            continue
        try:
            if os.path.samefile(src, dst):
                continue
        except OSError:
            pass
        try:
            src_mtime = src.stat().st_mtime
            dst_mtime = dst.stat().st_mtime
        except OSError:
            continue
        if src_mtime > dst_mtime + 0.01:
            shutil.copy2(src, dst)
        elif dst_mtime > src_mtime + 0.01:
            shutil.copy2(dst, src)


def copy_install_files_back(app_root: Path, userdata: Path) -> None:
    sync_copied_files(app_root, userdata)
