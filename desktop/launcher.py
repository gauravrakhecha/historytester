"""QuantDesk desktop launcher.

Ensures one background Streamlit server is running, opens a window, and exits.
The server stops only from Stop QuantDesk, uninstall/upgrade, or idle shutdown.
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parent
APP_ROOT = DESKTOP_DIR.parent
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from server_lock import (  # noqa: E402
    clear_server_meta,
    read_server_meta,
    server_lock_held,
    write_server_meta,
)
from userdata import (  # noqa: E402
    copy_install_files_back,
    prepare_userdata,
    runtime_dir,
    unlink_install_paths,
)

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
DEFAULT_PORT = 8501
PORT_SCAN_END = 8549
HEALTH_PATH = "/_stcore/health"
HEALTH_WAIT_SECONDS = 90
MUTEX_NAME = "Local\\QuantDeskLauncher"
_MUTEX_HANDLE = None
_LOCK_FD = None


def _python_exe() -> Path:
    candidate = APP_ROOT / "python" / "python.exe"
    if candidate.is_file():
        return candidate
    return Path(sys.executable)


def _log_path() -> Path:
    return runtime_dir() / "launcher.log"


def log(message: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " | " + message
    try:
        with _log_path().open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    if sys.stdout and sys.stdout.isatty():
        print(message)


def alert(message: str, error: bool = True) -> None:
    log(message)
    if os.environ.get("QUANTDESK_HEADLESS") == "1":
        print(message, file=sys.stderr)
        return
    if os.name == "nt":
        try:
            import ctypes

            flags = 0x10 if error else 0x40
            ctypes.windll.user32.MessageBoxW(None, message, "QuantDesk", flags)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def read_state() -> dict:
    return read_server_meta()


def write_state(data: dict) -> None:
    current = read_state()
    current.update(data)
    write_server_meta(current)


def clear_state() -> None:
    clear_server_meta()


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil

        return psutil.pid_exists(pid) and psutil.Process(pid).is_running()
    except Exception:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _cmdline_args(pid: int) -> list[str]:
    try:
        import psutil

        return list(psutil.Process(pid).cmdline() or [])
    except Exception:
        return []


def _norm(path: Path | str) -> str:
    text = os.path.normcase(os.path.abspath(str(path)))
    return text


def _process_exe(pid: int) -> Path | None:
    try:
        import psutil

        return Path(psutil.Process(pid).exe()).resolve()
    except Exception:
        return None


def _process_cwd(pid: int) -> Path | None:
    try:
        import psutil

        return Path(psutil.Process(pid).cwd())
    except Exception:
        return None


def _embedded_python_paths() -> set[str]:
    paths = []
    for name in ("python.exe", "pythonw.exe"):
        candidate = APP_ROOT / "python" / name
        if candidate.exists():
            paths.append(_norm(candidate.resolve()))
    if not paths:
        paths.append(_norm(Path(sys.executable).resolve()))
    return set(paths)


def _resolved_arg(pid: int, arg: str) -> Path | None:
    raw = Path(arg)
    if not raw.is_absolute():
        cwd = _process_cwd(pid)
        if cwd is None:
            return None
        raw = cwd / raw
    try:
        return raw.resolve()
    except OSError:
        return raw


def cmdline_is_this_server(pid: int) -> bool | None:
    """True/False if cmdline can be read; None if it cannot be verified."""
    args = _cmdline_args(pid)
    if not args:
        return None
    expected = os.path.normcase(str((DESKTOP_DIR / "server.py").resolve()))
    for arg in args:
        resolved = _resolved_arg(pid, arg)
        if resolved is None:
            continue
        try:
            actual = os.path.normcase(str(resolved.resolve()))
        except OSError:
            actual = os.path.normcase(str(resolved))
        if actual == expected:
            return True
    return False


def classify_pid(pid: int | None) -> str:
    """Return ours, foreign, dead, or unverifiable."""
    if not pid or not pid_alive(pid):
        return "dead"
    cmdline = cmdline_is_this_server(int(pid))
    exe = _process_exe(int(pid))
    if cmdline is True:
        if exe is None:
            return "ours"
        if _norm(exe.resolve()) in _embedded_python_paths():
            return "ours"
        return "foreign"
    if cmdline is False:
        return "foreign"
    return "unverifiable"


def is_quantdesk_server(pid: int | None) -> bool:
    return classify_pid(pid) == "ours"


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        try:
            sock.connect(("127.0.0.1", port))
        except OSError:
            return True
    return False


def health_ok(port: int, timeout: float = 2.0) -> bool:
    url = f"http://127.0.0.1:{port}{HEALTH_PATH}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def wait_for_health(port: int, seconds: int | None = None) -> bool:
    if seconds is None:
        seconds = HEALTH_WAIT_SECONDS
    deadline = time.time() + seconds
    while time.time() < deadline:
        if health_ok(port):
            return True
        time.sleep(0.4)
    return False


def listener_pid(port: int) -> int | None:
    try:
        import psutil
    except Exception:
        return None
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if (
                conn.laddr
                and conn.laddr.port == port
                and conn.status == "LISTEN"
                and conn.pid
            ):
                return int(conn.pid)
    except (psutil.Error, PermissionError):
        return None
    return None


def _scan_server_listeners() -> tuple[int, int] | None:
    for port in range(DEFAULT_PORT, PORT_SCAN_END + 1):
        listen = listener_pid(port)
        if listen and is_quantdesk_server(listen):
            return int(listen), port
    return None


def _port_for_pid(pid: int) -> int | None:
    for port in range(DEFAULT_PORT, PORT_SCAN_END + 1):
        if listener_pid(port) == pid:
            return port
    return None


def existing_quantdesk_server() -> tuple[int, int] | None:
    meta = read_state()
    pid = meta.get("pid")
    port = int(meta.get("port") or 0)
    if server_lock_held():
        if pid and classify_pid(pid) == "ours":
            found_port = port or _port_for_pid(int(pid))
            if found_port:
                return int(pid), int(found_port)
        scanned = _scan_server_listeners()
        if scanned:
            return scanned
        return None
    if pid and is_quantdesk_server(pid):
        found_port = port or _port_for_pid(int(pid))
        if found_port:
            return int(pid), int(found_port)
    return _scan_server_listeners()


def pick_port() -> int:
    if port_free(DEFAULT_PORT) or port_held_by_quantdesk(DEFAULT_PORT):
        return DEFAULT_PORT
    for port in range(DEFAULT_PORT + 1, PORT_SCAN_END + 1):
        if port_free(port):
            return port
    raise RuntimeError("No free localhost port was found for QuantDesk.")


def port_held_by_quantdesk(port: int) -> bool:
    pid = listener_pid(port)
    return bool(pid and is_quantdesk_server(pid))


def _kernel32():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.ReleaseMutex.restype = wintypes.BOOL
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel32


class StartupLock:
    """Serialize launcher startup so concurrent clicks start only one server."""

    def __enter__(self) -> "StartupLock":
        global _MUTEX_HANDLE, _LOCK_FD
        if os.name == "nt":
            kernel32 = _kernel32()
            handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
            if not handle:
                raise RuntimeError("Could not create the QuantDesk startup lock.")
            wait = kernel32.WaitForSingleObject(handle, 120000)
            if wait not in (0, 0x00000080):
                kernel32.CloseHandle(handle)
                raise RuntimeError("Timed out waiting for QuantDesk startup.")
            _MUTEX_HANDLE = handle
            return self
        import fcntl

        path = runtime_dir() / "startup.lock"
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
        deadline = time.time() + 120
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() >= deadline:
                    os.close(fd)
                    raise RuntimeError("Timed out waiting for QuantDesk startup.")
                time.sleep(0.1)
        _LOCK_FD = fd
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        global _MUTEX_HANDLE, _LOCK_FD
        if os.name == "nt" and _MUTEX_HANDLE:
            kernel32 = _kernel32()
            kernel32.ReleaseMutex(_MUTEX_HANDLE)
            kernel32.CloseHandle(_MUTEX_HANDLE)
            _MUTEX_HANDLE = None
            return
        if _LOCK_FD is not None:
            import fcntl

            fcntl.flock(_LOCK_FD, fcntl.LOCK_UN)
            os.close(_LOCK_FD)
            _LOCK_FD = None


def _streamlit_env(userdata: Path, port: int) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(APP_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["QUANTDESK_USERDATA"] = str(userdata)
    env["QUANTDESK_DATA_DIR"] = str(userdata / "data")
    env["QUANTDESK_DATALAKE_DIR"] = str(userdata / "datalake")
    env["MODULAR_DB_FILE"] = str(userdata / "quantdesk_data.db")
    env["QUANTDESK_PORT"] = str(port)
    env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    env["STREAMLIT_SERVER_HEADLESS"] = "true"
    env["STREAMLIT_SERVER_ADDRESS"] = "127.0.0.1"
    env["NUMBA_CACHE_DIR"] = str(runtime_dir() / "numba")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    Path(env["NUMBA_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
    return env


def start_server(port: int, userdata: Path) -> subprocess.Popen:
    python = _python_exe()
    log_file = (runtime_dir() / "streamlit.log").open("a", encoding="utf-8")
    cmd = [str(python), str(DESKTOP_DIR / "server.py")]
    kwargs: dict = {
        "cwd": str(userdata),
        "env": _streamlit_env(userdata, port),
        "stdout": log_file,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
        kwargs["close_fds"] = False
    proc = subprocess.Popen(cmd, **kwargs)
    write_state({"pid": proc.pid, "port": port, "userdata": str(userdata)})
    log(f"Started QuantDesk server pid={proc.pid} port={port}")
    return proc


def stop_pid(pid: int | None) -> bool:
    if not pid:
        return True
    status = classify_pid(pid)
    if status == "dead":
        return True
    if status != "ours":
        log(f"Refusing to stop pid {pid}: {status}")
        return False
    if classify_pid(pid) != "ours":
        log(f"Refusing to stop pid {pid}: identity changed before kill")
        return False
    try:
        import psutil

        if not psutil.pid_exists(pid):
            return True
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except psutil.Error:
                pass
        try:
            parent.terminate()
        except psutil.Error:
            pass
        gone, alive = psutil.wait_procs([parent, *children], timeout=8)
        for leftover in alive:
            try:
                leftover.kill()
            except psutil.Error:
                pass
    except Exception:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                return False
    return not pid_alive(pid)


def _candidate_pids() -> list[int]:
    found: list[int] = []
    meta = read_state()
    pid = meta.get("pid")
    if pid:
        found.append(int(pid))
    for port in range(DEFAULT_PORT, PORT_SCAN_END + 1):
        listen = listener_pid(port)
        if listen:
            found.append(int(listen))
    unique: list[int] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def stop_server() -> bool:
    state = read_state()
    ok = True
    stopped: set[int] = set()
    lock_held = server_lock_held()
    recorded = state.get("pid")
    if recorded and pid_alive(recorded):
        status = classify_pid(recorded)
        if status == "unverifiable":
            log(f"Stop failed; recorded pid {recorded} cannot be verified")
            return False
        if status == "ours":
            ok = stop_pid(recorded) and ok
            stopped.add(int(recorded))
    for pid in _candidate_pids():
        if pid in stopped or not pid_alive(pid):
            continue
        status = classify_pid(pid)
        if status == "ours":
            ok = stop_pid(pid) and ok
            stopped.add(pid)
        elif status == "unverifiable" and lock_held:
            log(f"Stop failed; locked pid {pid} cannot be verified")
            return False
    if not ok or server_lock_held():
        log("Stop failed; leaving the state file in place")
        return False
    userdata = Path(state["userdata"]) if state.get("userdata") else None
    if userdata:
        copy_install_files_back(APP_ROOT, userdata)
    clear_state()
    log("Stopped QuantDesk")
    return True


def edge_executable() -> Path | None:
    candidates = []
    for key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        root = os.environ.get(key)
        if root:
            candidates.append(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    for path in candidates:
        if path.is_file():
            return path
    return None


def open_app_window(port: int) -> None:
    url = f"http://127.0.0.1:{port}"
    profile = runtime_dir() / "edge-profile"
    profile.mkdir(parents=True, exist_ok=True)
    edge = edge_executable()
    if edge is not None:
        subprocess.Popen(
            [
                str(edge),
                f"--app={url}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--disable-extensions",
                "--disable-features=Translate",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            close_fds=True,
        )
        log(f"Opened Edge app window at {url}")
        return
    webbrowser.open(url)
    log(f"Opened default browser at {url}")


def prepare_only() -> Path:
    return prepare_userdata(APP_ROOT)


def prepare_uninstall_or_upgrade() -> None:
    if not stop_server():
        raise RuntimeError("QuantDesk could not stop the running server.")
    unlink_install_paths(APP_ROOT)
    log("Unlinked install-folder data paths")


def run_interactive(headless: bool, no_browser: bool, stub_browser: bool) -> int:
    error = None
    port = DEFAULT_PORT
    with StartupLock():
        userdata = prepare_userdata(APP_ROOT)
        existing = existing_quantdesk_server()
        if existing:
            _pid, port = existing
            write_state({"pid": _pid, "port": port, "userdata": str(userdata)})
            log(f"QuantDesk server pid={_pid} is starting or running on port {port}")
        elif server_lock_held():
            error = (
                "QuantDesk is already running, but this window could not find it.\n\n"
                f"See the log file:\n{_log_path()}"
            )
        else:
            port = pick_port()
            if port != DEFAULT_PORT:
                log(
                    f"Port {DEFAULT_PORT} is used by another program; "
                    f"QuantDesk will use port {port}."
                )
            start_server(port, userdata)

        if error is None and not wait_for_health(port):
            error = (
                "QuantDesk started but the page did not become ready.\n\n"
                f"See the log file:\n{_log_path()}\n{runtime_dir() / 'streamlit.log'}"
            )

    if error:
        alert(error)
        return 1

    print(f"http://127.0.0.1:{port}")
    if headless or no_browser or stub_browser:
        return 0
    open_app_window(port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start or stop QuantDesk")
    parser.add_argument("--stop", action="store_true", help="Stop the QuantDesk server")
    parser.add_argument("--headless", action="store_true", help="Start the server and exit")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a window")
    parser.add_argument("--stub-browser", action="store_true", help="Skip opening a window")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--prepare-uninstall", action="store_true")
    parser.add_argument("--prepare-upgrade", action="store_true")
    args = parser.parse_args(argv)

    if args.headless or args.no_browser or args.stub_browser:
        os.environ["QUANTDESK_HEADLESS"] = "1"

    try:
        if args.stop:
            with StartupLock():
                if not stop_server():
                    return 1
            return 0
        if args.prepare_uninstall or args.prepare_upgrade:
            with StartupLock():
                prepare_uninstall_or_upgrade()
            return 0
        if args.prepare_only:
            path = prepare_only()
            print(path)
            return 0
        return run_interactive(
            headless=args.headless,
            no_browser=args.no_browser,
            stub_browser=args.stub_browser,
        )
    except Exception as exc:
        alert(f"QuantDesk could not start.\n\n{exc}\n\n{traceback.format_exc()}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
