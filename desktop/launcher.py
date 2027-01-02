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
IDLE_SECONDS = 90
STATE_NAME = "state.json"
WATCHER_NAME = "watcher.pid"
_JOB_HANDLE = None


def _python_exe() -> Path:
    candidate = APP_ROOT / "python" / "python.exe"
    if candidate.is_file():
        return candidate
    return Path(sys.executable)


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


def _cmdline_text(pid: int) -> str:
    try:
        import psutil

        proc = psutil.Process(pid)
        parts = proc.cmdline() or []
        exe = ""
        try:
            exe = proc.exe() or ""
        except psutil.Error:
            pass
        return " ".join([exe, *parts]).lower()
    except Exception:
        return ""


def is_quantdesk_server(pid: int | None) -> bool:
    if not pid or not pid_alive(pid):
        return False
    text = _cmdline_text(int(pid))
    install = str(APP_ROOT).lower()
    python_dir = str(APP_ROOT / "python").lower()
    if install not in text and python_dir not in text:
        return False
    return "streamlit" in text or "app_main.py" in text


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


def wait_for_health(port: int, seconds: int = 90) -> bool:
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


def port_held_by_quantdesk(port: int) -> bool:
    pid = listener_pid(port)
    if pid and is_quantdesk_server(pid):
        return True
    state = read_state()
    return bool(
        int(state.get("port") or 0) == port
        and is_quantdesk_server(state.get("pid"))
        and health_ok(port)
    )


def already_running() -> tuple[int, int] | None:
    state = read_state()
    pid = state.get("pid")
    port = int(state.get("port") or 0)
    if port and health_ok(port) and is_quantdesk_server(pid):
        return int(pid), port
    listen = listener_pid(DEFAULT_PORT)
    if listen and is_quantdesk_server(listen) and health_ok(DEFAULT_PORT):
        return int(listen), DEFAULT_PORT
    return None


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


def _assign_kill_on_close_job(pid: int) -> None:
    """If this launcher is killed, Windows closes the job and the server exits."""
    global _JOB_HANDLE
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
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
        return
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = job_object_limit_kill_on_job_close
    if not kernel32.SetInformationJobObject(
        handle,
        job_object_extended_limit_information,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        kernel32.CloseHandle(handle)
        return
    proc = kernel32.OpenProcess(
        process_set_quota | process_terminate | process_set_information,
        False,
        pid,
    )
    if not proc:
        kernel32.CloseHandle(handle)
        return
    assigned = kernel32.AssignProcessToJobObject(handle, proc)
    kernel32.CloseHandle(proc)
    if not assigned:
        kernel32.CloseHandle(handle)
        return
    _JOB_HANDLE = handle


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
        _assign_kill_on_close_job(proc.pid)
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
    return pid_alive(pid)


def claim_watcher() -> None:
    _watcher_path().write_text(str(os.getpid()), encoding="utf-8")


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
    userdata = prepare_userdata(APP_ROOT)
    running = already_running()
    if running:
        _pid, port = running
        log(f"QuantDesk already running on port {port}")
        if headless or no_browser:
            print(f"http://127.0.0.1:{port}")
            return 0
        mode = open_app_window(port)
        if watcher_alive():
            log("Another QuantDesk window watcher is already running")
            return 0
        claim_watcher()
        try:
            watch_until_closed(port, mode, userdata)
        finally:
            release_watcher()
        return 0

    if not port_free(DEFAULT_PORT) and not port_held_by_quantdesk(DEFAULT_PORT):
        alert(
            "QuantDesk needs port 8501, but another program is already using it.\n\n"
            "Close that program, then open QuantDesk again.\n\n"
            "Upstox login expects http://localhost:8501."
        )
        return 1

    port = DEFAULT_PORT
    proc = start_server(port, userdata, detach=headless)
    if not wait_for_health(port):
        stop_server()
        alert(
            "QuantDesk started but the page did not become ready.\n\n"
            f"See the log file:\n{_log_path()}\n{runtime_dir() / 'streamlit.log'}"
        )
        return 1
    print(f"http://127.0.0.1:{port}")
    if headless or no_browser:
        return 0
    mode = open_app_window(port)
    claim_watcher()
    try:
        watch_until_closed(port, mode, userdata)
    finally:
        release_watcher()
    if proc.poll() is None:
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
    args = parser.parse_args(argv)

    if args.headless:
        os.environ["QUANTDESK_HEADLESS"] = "1"

    try:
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
