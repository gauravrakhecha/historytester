"""QuantDesk desktop launcher.

Starts Streamlit hidden on localhost, opens an app window, and stops the
server when that window closes. Packaging only: does not change quantdesk/.
"""
from __future__ import annotations

import argparse
import json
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

from userdata import (  # noqa: E402
    copy_install_files_back,
    prepare_userdata,
    runtime_dir,
    sync_copied_files,
    unlink_install_paths,
)

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
DEFAULT_PORT = 8501
HEALTH_PATH = "/_stcore/health"
HEALTH_WAIT_SECONDS = 90
IDLE_SECONDS = 90
STATE_NAME = "state.json"
WATCHER_NAME = "watcher.pid"
MUTEX_NAME = "Local\\QuantDeskLauncher"
_JOB_HANDLE = None
_MUTEX_HANDLE = None
_LOCK_FD = None


def _python_exe() -> Path:
    candidate = APP_ROOT / "python" / "python.exe"
    if candidate.is_file():
        return candidate
    return Path(sys.executable)


def _pythonw_exe() -> Path:
    candidate = APP_ROOT / "python" / "pythonw.exe"
    if candidate.is_file():
        return candidate
    return _python_exe()


def _state_path() -> Path:
    return runtime_dir() / STATE_NAME


def _watcher_path() -> Path:
    return runtime_dir() / WATCHER_NAME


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
    path = _state_path()
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(data: dict) -> None:
    current = read_state()
    current.update(data)
    _state_path().write_text(json.dumps(current, indent=2), encoding="utf-8")


def clear_state() -> None:
    path = _state_path()
    if path.exists():
        path.unlink()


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


def _arg_matches(arg: str, expected: Path) -> bool:
    try:
        return Path(arg).resolve() == expected.resolve()
    except OSError:
        return os.path.normcase(os.path.abspath(arg)) == os.path.normcase(str(expected))


def is_quantdesk_server(pid: int | None) -> bool:
    if not pid or not pid_alive(pid):
        return False
    expected = APP_ROOT / "app_main.py"
    return any(_arg_matches(arg, expected) for arg in _cmdline_args(int(pid)))


def is_quantdesk_launcher(pid: int | None) -> bool:
    if not pid or not pid_alive(pid):
        return False
    expected = DESKTOP_DIR / "launcher.py"
    return any(_arg_matches(arg, expected) for arg in _cmdline_args(int(pid)))


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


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


def existing_quantdesk_server() -> tuple[int, int] | None:
    """Return a verified QuantDesk server even if health is not ready yet."""
    state = read_state()
    pid = state.get("pid")
    port = int(state.get("port") or DEFAULT_PORT)
    if is_quantdesk_server(pid):
        return int(pid), port
    listen = listener_pid(DEFAULT_PORT)
    if listen and is_quantdesk_server(listen):
        return int(listen), DEFAULT_PORT
    return None


def port_held_by_quantdesk(port: int) -> bool:
    pid = listener_pid(port)
    if pid and is_quantdesk_server(pid):
        return True
    state = read_state()
    return int(state.get("port") or 0) == port and is_quantdesk_server(state.get("pid"))


class StartupLock:
    """Serialize launcher startup so a second click cannot start another server."""

    def __enter__(self) -> "StartupLock":
        global _MUTEX_HANDLE, _LOCK_FD
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CreateMutexW.argtypes = [
                wintypes.LPVOID,
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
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
        fcntl.flock(fd, fcntl.LOCK_EX)
        _LOCK_FD = fd
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        global _MUTEX_HANDLE, _LOCK_FD
        if os.name == "nt" and _MUTEX_HANDLE:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.ReleaseMutex.restype = wintypes.BOOL
            kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.ReleaseMutex(_MUTEX_HANDLE)
            kernel32.CloseHandle(_MUTEX_HANDLE)
            _MUTEX_HANDLE = None
            return
        if _LOCK_FD is not None:
            import fcntl

            fcntl.flock(_LOCK_FD, fcntl.LOCK_UN)
            os.close(_LOCK_FD)
            _LOCK_FD = None


def _streamlit_env(userdata: Path) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(APP_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["QUANTDESK_USERDATA"] = str(userdata)
    env["QUANTDESK_DATA_DIR"] = str(userdata / "data")
    env["QUANTDESK_DATALAKE_DIR"] = str(userdata / "datalake")
    env["MODULAR_DB_FILE"] = str(userdata / "quantdesk_data.db")
    env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    env["STREAMLIT_SERVER_HEADLESS"] = "true"
    env["STREAMLIT_SERVER_ADDRESS"] = "127.0.0.1"
    env["NUMBA_CACHE_DIR"] = str(runtime_dir() / "numba")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    Path(env["NUMBA_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
    return env


def _assign_kill_on_close_job(pid: int) -> bool:
    """If this launcher is killed, Windows closes the job and the server exits."""
    global _JOB_HANDLE
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    job_object_extended_limit_information = 9
    job_object_limit_kill_on_job_close = 0x2000
    process_set_quota = 0x0100
    process_terminate = 0x0001
    process_set_information = 0x0200

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        log("CreateJobObjectW failed; falling back to PID-watch shutdown")
        return False
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = job_object_limit_kill_on_job_close
    if not kernel32.SetInformationJobObject(
        handle,
        job_object_extended_limit_information,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        kernel32.CloseHandle(handle)
        log("SetInformationJobObject failed; falling back to PID-watch shutdown")
        return False
    proc = kernel32.OpenProcess(
        process_set_quota | process_terminate | process_set_information,
        False,
        pid,
    )
    if not proc:
        kernel32.CloseHandle(handle)
        log("OpenProcess for job object failed; falling back to PID-watch shutdown")
        return False
    assigned = kernel32.AssignProcessToJobObject(handle, proc)
    kernel32.CloseHandle(proc)
    if not assigned:
        kernel32.CloseHandle(handle)
        log("AssignProcessToJobObject failed; falling back to PID-watch shutdown")
        return False
    _JOB_HANDLE = handle
    return True


def start_pid_watch(server_pid: int) -> None:
    cmd = [
        str(_pythonw_exe()),
        str(DESKTOP_DIR / "launcher.py"),
        "--watch-shutdown",
        "--server-pid",
        str(server_pid),
        "--launcher-pid",
        str(os.getpid()),
    ]
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        kwargs["close_fds"] = False
    subprocess.Popen(cmd, **kwargs)
    log(f"Started PID-watch shutdown for server {server_pid}")


def watch_shutdown(server_pid: int, launcher_pid: int) -> int:
    while pid_alive(launcher_pid):
        if not pid_alive(server_pid):
            return 0
        time.sleep(1)
    if is_quantdesk_server(server_pid):
        stop_pid(server_pid)
    return 0


def start_server(port: int, userdata: Path, detach: bool) -> subprocess.Popen:
    python = _python_exe()
    log_file = (runtime_dir() / "streamlit.log").open("a", encoding="utf-8")
    cmd = [
        str(python),
        "-m",
        "streamlit",
        "run",
        str(APP_ROOT / "app_main.py"),
        "--server.headless=true",
        "--server.address=127.0.0.1",
        f"--server.port={port}",
        "--browser.gatherUsageStats=false",
        "--server.fileWatcherType=none",
    ]
    kwargs: dict = {
        "cwd": str(userdata),
        "env": _streamlit_env(userdata),
        "stdout": log_file,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        if detach:
            flags |= DETACHED_PROCESS
        kwargs["creationflags"] = flags
        kwargs["close_fds"] = False
    proc = subprocess.Popen(cmd, **kwargs)
    write_state({"pid": proc.pid, "port": port, "userdata": str(userdata)})
    if not detach:
        if not _assign_kill_on_close_job(proc.pid):
            start_pid_watch(proc.pid)
    log(f"Started Streamlit pid={proc.pid} port={port}")
    return proc


def stop_pid(pid: int | None) -> None:
    if not pid:
        return
    if not is_quantdesk_server(pid):
        log(f"Refusing to stop pid {pid}: not a QuantDesk Streamlit process")
        return
    try:
        import psutil

        if not psutil.pid_exists(pid):
            return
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
                pass


def stop_created_server(pid: int | None) -> None:
    """Stop only the server this launcher started."""
    if not pid:
        return
    stop_pid(pid)
    state = read_state()
    if state.get("pid") == pid:
        userdata = Path(state["userdata"]) if state.get("userdata") else None
        if userdata:
            copy_install_files_back(APP_ROOT, userdata)
        clear_state()


def stop_edge_profile(profile: Path) -> None:
    try:
        import psutil
    except Exception:
        return
    needle = str(profile).lower()
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "msedge" in name and needle in cmd:
                proc.terminate()
        except (psutil.Error, TypeError):
            continue


def stop_server() -> None:
    state = read_state()
    stop_pid(state.get("pid"))
    listen = listener_pid(int(state.get("port") or DEFAULT_PORT))
    if listen and listen != state.get("pid"):
        stop_pid(listen)
    profile = runtime_dir() / "edge-profile"
    stop_edge_profile(profile)
    userdata = Path(state["userdata"]) if state.get("userdata") else None
    if userdata:
        copy_install_files_back(APP_ROOT, userdata)
    clear_state()
    watcher = _watcher_path()
    if watcher.exists():
        watcher.unlink()
    log("Stopped QuantDesk")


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


def edge_profile_running(profile: Path) -> bool:
    try:
        import psutil
    except Exception:
        return False
    needle = str(profile).lower()
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "msedge" in name and needle in cmd:
                return True
        except (psutil.Error, TypeError):
            continue
    return False


def open_app_window(port: int) -> str:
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
        return "edge"
    webbrowser.open(url)
    log(f"Opened default browser at {url}")
    return "browser"


def port_has_clients(port: int) -> bool:
    try:
        import psutil
    except Exception:
        return True
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if conn.laddr and conn.laddr.port == port and conn.status == "ESTABLISHED":
                return True
            if conn.raddr and conn.raddr.port == port and conn.status == "ESTABLISHED":
                return True
    except (psutil.Error, PermissionError):
        return True
    return False


def watcher_alive() -> bool:
    path = _watcher_path()
    if not path.is_file():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    return is_quantdesk_launcher(pid)


def claim_watcher() -> bool:
    path = _watcher_path()
    payload = str(os.getpid()).encode("utf-8")
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        if watcher_alive():
            return False
        try:
            path.unlink()
        except OSError:
            return False
        return claim_watcher()
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return True


def release_watcher() -> None:
    path = _watcher_path()
    if not path.is_file():
        return
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pid = None
    if pid in (None, os.getpid()):
        path.unlink()


def watch_until_closed(port: int, mode: str, userdata: Path) -> None:
    idle_since = None
    edge_seen = False
    profile = runtime_dir() / "edge-profile"
    started = time.time()
    while True:
        state = read_state()
        if not health_ok(port, timeout=1.5) and not is_quantdesk_server(state.get("pid")):
            break
        sync_copied_files(APP_ROOT, userdata)
        if mode == "edge":
            running = edge_profile_running(profile)
            if running:
                edge_seen = True
            elif edge_seen or (time.time() - started) > 20:
                time.sleep(2)
                if not edge_profile_running(profile):
                    break
        else:
            if port_has_clients(port):
                idle_since = None
            else:
                idle_since = idle_since or time.time()
                if time.time() - idle_since >= IDLE_SECONDS:
                    break
        time.sleep(1)
    stop_server()


def prepare_only() -> Path:
    return prepare_userdata(APP_ROOT)


def prepare_uninstall_or_upgrade() -> None:
    stop_server()
    unlink_install_paths(APP_ROOT)
    log("Unlinked install-folder data paths")


def run_interactive(headless: bool, no_browser: bool) -> int:
    leave_running = headless or no_browser
    created_pid = None
    proc = None
    with StartupLock():
        userdata = prepare_userdata(APP_ROOT)
        existing = existing_quantdesk_server()
        if existing:
            _pid, port = existing
            log(f"QuantDesk server pid={_pid} is starting or running on port {port}")
        else:
            if not port_free(DEFAULT_PORT) and not port_held_by_quantdesk(DEFAULT_PORT):
                alert(
                    "QuantDesk needs port 8501, but another program is already using it.\n\n"
                    "Close that program, then open QuantDesk again.\n\n"
                    "Upstox login expects http://localhost:8501."
                )
                return 1
            port = DEFAULT_PORT
            proc = start_server(port, userdata, detach=leave_running)
            created_pid = proc.pid

        if not wait_for_health(port):
            if created_pid is not None:
                stop_created_server(created_pid)
                alert(
                    "QuantDesk started but the page did not become ready.\n\n"
                    f"See the log file:\n{_log_path()}\n{runtime_dir() / 'streamlit.log'}"
                )
            else:
                alert(
                    "QuantDesk is already starting, but the page did not become ready.\n\n"
                    "Wait a minute, then open QuantDesk again."
                )
            return 1
        print(f"http://127.0.0.1:{port}")
        if leave_running:
            return 0

    mode = open_app_window(port)
    if not claim_watcher():
        log("Another QuantDesk window watcher is already running")
        return 0
    try:
        watch_until_closed(port, mode, userdata)
    finally:
        release_watcher()
    if proc is not None and proc.poll() is None:
        stop_pid(proc.pid)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start or stop QuantDesk")
    parser.add_argument("--stop", action="store_true", help="Stop the QuantDesk server")
    parser.add_argument("--headless", action="store_true", help="Start the server and exit")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a window")
    parser.add_argument("--prepare-only", action="store_true", help="Create user-data links and seed defaults")
    parser.add_argument("--prepare-uninstall", action="store_true")
    parser.add_argument("--prepare-upgrade", action="store_true")
    parser.add_argument("--watch-shutdown", action="store_true")
    parser.add_argument("--server-pid", type=int)
    parser.add_argument("--launcher-pid", type=int)
    args = parser.parse_args(argv)

    if args.headless or args.no_browser:
        os.environ["QUANTDESK_HEADLESS"] = "1"

    try:
        if args.watch_shutdown:
            return watch_shutdown(int(args.server_pid or 0), int(args.launcher_pid or 0))
        if args.stop:
            stop_server()
            return 0
        if args.prepare_uninstall or args.prepare_upgrade:
            prepare_uninstall_or_upgrade()
            return 0
        if args.prepare_only:
            path = prepare_only()
            print(path)
            return 0
        return run_interactive(headless=args.headless, no_browser=args.no_browser)
    except Exception as exc:
        alert(f"QuantDesk could not start.\n\n{exc}\n\n{traceback.format_exc()}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
