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
import stat
import sys
import time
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
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def documents_dir() -> Path:
    """Return the real Documents folder, including OneDrive redirection on Windows."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", wintypes.BYTE * 8),
                ]

            folderid_documents = GUID(
                0xFDD39AD0,
                0x238F,
                0x46AF,
                (wintypes.BYTE * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7),
            )
            path_ptr = ctypes.c_wchar_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(folderid_documents),
                0,
                None,
                ctypes.byref(path_ptr),
            )
            if hr == 0 and path_ptr.value:
                documents = Path(path_ptr.value)
                ctypes.windll.ole32.CoTaskMemFree(path_ptr)
                return documents
        except Exception:
            pass
    return Path.home() / "Documents"


def default_userdata_dir() -> Path:
    override = os.environ.get("QUANTDESK_USERDATA")
    if override:
        return Path(override)
    saved = _saved_userdata_path()
    if saved is not None:
        return saved
    return documents_dir() / "QuantDesk"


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
    """True for symlinks and junctions, including broken ones."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            return True
    except OSError:
        pass
    if os.name != "nt":
        return False
    try:
        import ctypes

        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs in (-1, INVALID_FILE_ATTRIBUTES):
            return False
        return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)
    except Exception:
        return False


def _is_regular_file(path: Path) -> bool:
    try:
        return path.is_file() and not is_link(path)
    except OSError:
        return False


def _files_identical(left: Path, right: Path) -> bool:
    try:
        if not left.is_file() or not right.is_file():
            return False
        if left.stat().st_size != right.stat().st_size:
            return False
        return left.read_bytes() == right.read_bytes()
    except OSError:
        return False


def _backup_file(path: Path, label: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.{label}-{stamp}")
    suffix = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.{label}-{stamp}-{suffix}")
        suffix += 1
    shutil.copy2(path, backup)
    return backup


def reconcile_copied_file(install_path: Path, user_path: Path) -> None:
    """Keep the newest install/user copy before any relink or delete.

    Copy fallback writes keys and DB rows to the install folder. After an
    unclean exit those bytes may be newer than the user-folder copy. Never
    drop an install-side regular file unless the user folder already has the
    same content.
    """
    install_regular = _is_regular_file(install_path)
    user_exists = user_path.is_file()
    if not install_regular:
        return
    user_path.parent.mkdir(parents=True, exist_ok=True)
    if not user_exists:
        shutil.copy2(install_path, user_path)
        return
    if _files_identical(install_path, user_path):
        return

    install_empty = install_path.stat().st_size == 0
    user_empty = user_path.stat().st_size == 0
    if install_empty and not user_empty:
        return
    if user_empty and not install_empty:
        shutil.copy2(install_path, user_path)
        return

    install_mtime = install_path.stat().st_mtime
    user_mtime = user_path.stat().st_mtime
    if install_mtime > user_mtime + 0.01:
        _backup_file(user_path, "bak")
        shutil.copy2(install_path, user_path)
        return
    if user_mtime > install_mtime + 0.01:
        _backup_file(install_path, "install-bak")
        return

    # Same mtime, different content: keep both, and prefer the install copy
    # because copy-fallback writes land there first.
    _backup_file(user_path, "bak")
    _backup_file(install_path, "install-bak")
    shutil.copy2(install_path, user_path)


def reconcile_copied_files(app_root: Path, userdata: Path) -> None:
    userdata.mkdir(parents=True, exist_ok=True)
    for name in LINKED_FILES:
        reconcile_copied_file(app_root / name, userdata / name)
        if name == "quantdesk_data.db":
            for suffix in ("-wal", "-shm"):
                reconcile_copied_file(
                    app_root / f"{name}{suffix}",
                    userdata / f"{name}{suffix}",
                )


def _migrate_dir(src: Path, dst: Path) -> None:
    if is_link(src) or not src.exists():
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
    if _is_regular_file(src) and not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))


def _remove_link_or_empty(path: Path) -> None:
    if not is_link(path) and not path.exists() and not path.is_symlink():
        return
    if is_link(path) or path.is_symlink():
        if path.is_dir() and not path.is_symlink():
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
    if is_link(link) or link.exists() or link.is_symlink():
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
    if not target.exists() and link.name == ".env":
        target.write_text("", encoding="utf-8")
    if is_link(link) or link.is_symlink():
        try:
            if link.exists() and target.exists() and os.path.samefile(link, target):
                return True
        except OSError:
            pass
        _remove_link_or_empty(link)
    elif _is_regular_file(link):
        reconcile_copied_file(link, target)
        if not target.exists():
            shutil.copy2(link, target)
        if not _files_identical(link, target):
            _backup_file(link, "install-bak")
            shutil.copy2(target, link)
        if _files_identical(link, target):
            link.unlink()
        else:
            # Never delete an install copy whose bytes are not in the user folder.
            return False
    try:
        if target.exists():
            os.link(str(target), str(link))
            return True
    except OSError:
        pass
    try:
        if target.exists():
            os.symlink(str(target), str(link))
            return True
    except OSError:
        pass
    if target.exists():
        shutil.copy2(target, link)
    return False


def unlink_install_paths(app_root: Path) -> None:
    """Remove junctions/links in the install folder without deleting user data."""
    userdata = default_userdata_dir()
    saved = _saved_userdata_path()
    if saved is not None:
        userdata = saved
    reconcile_copied_files(app_root, userdata)
    for name in LINKED_DIRS + LINKED_FILES:
        path = app_root / name
        if is_link(path) or path.is_symlink():
            _remove_link_or_empty(path)
        elif _is_regular_file(path) and name in LINKED_FILES:
            user_copy = userdata / name
            if user_copy.exists() and _files_identical(path, user_copy):
                path.unlink()
            elif user_copy.exists():
                reconcile_copied_file(path, user_copy)
                if user_copy.exists() and _files_identical(path, user_copy):
                    path.unlink()
        wal = app_root / "quantdesk_data.db-wal"
        shm = app_root / "quantdesk_data.db-shm"
        for extra in (wal, shm):
            if extra.exists() and not is_link(extra):
                user_extra = userdata / extra.name
                if user_extra.exists() and _files_identical(extra, user_extra):
                    try:
                        extra.unlink()
                    except OSError:
                        pass


def _try_prepare(app_root: Path, userdata: Path) -> None:
    userdata.mkdir(parents=True, exist_ok=True)
    reconcile_copied_files(app_root, userdata)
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
    """If .env or the DB could not be linked, copy the newer bytes both ways."""
    for name in LINKED_FILES:
        src = app_root / name
        dst = userdata / name
        if _is_regular_file(src) or dst.exists():
            if _is_regular_file(src) and dst.exists() and _files_identical(src, dst):
                continue
            if _is_regular_file(src):
                reconcile_copied_file(src, dst)
            if dst.exists() and (not src.exists() or _is_regular_file(src)):
                try:
                    if src.exists() and os.path.samefile(src, dst):
                        continue
                except OSError:
                    pass
                if _is_regular_file(src) or not src.exists():
                    if not src.exists() or not _files_identical(src, dst):
                        shutil.copy2(dst, src)


def copy_install_files_back(app_root: Path, userdata: Path) -> None:
    sync_copied_files(app_root, userdata)
