"""Launcher lifecycle: one background server, Stop only kills a verified PID."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = ROOT / "desktop"
if str(DESKTOP) not in sys.path:
    sys.path.insert(0, str(DESKTOP))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import launcher  # noqa: E402


@pytest.fixture()
def isolated_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("QUANTDESK_USERDATA", str(tmp_path / "userdata"))
    monkeypatch.setenv("QUANTDESK_HEADLESS", "1")
    (tmp_path / "userdata").mkdir()
    return tmp_path


def test_three_concurrent_launches_start_one_server(isolated_runtime, monkeypatch):
    started: list[int] = []
    stopped: list[int] = []
    health_ready = threading.Event()
    server_pid = 4242

    def fake_start(port, userdata):
        started.append(server_pid)
        launcher.write_state({"pid": server_pid, "port": port, "userdata": str(userdata)})
        return SimpleNamespace(pid=server_pid, poll=lambda: None)

    monkeypatch.setattr(launcher, "prepare_userdata", lambda _root: isolated_runtime / "userdata")
    monkeypatch.setattr(launcher, "start_server", fake_start)
    monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=2.0: health_ready.is_set())
    monkeypatch.setattr(
        launcher,
        "existing_quantdesk_server",
        lambda: (server_pid, 8501) if started else None,
    )
    monkeypatch.setattr(launcher, "port_free", lambda port: not started)
    monkeypatch.setattr(launcher, "port_held_by_quantdesk", lambda port: bool(started))
    monkeypatch.setattr(launcher, "stop_pid", lambda pid: stopped.append(pid))
    monkeypatch.setattr(launcher, "stop_server", lambda: stopped.append(-1))
    monkeypatch.setattr(launcher, "HEALTH_WAIT_SECONDS", 5)
    monkeypatch.setattr(launcher, "open_app_window", lambda port: None)

    results: list[int] = []

    def run():
        results.append(
            launcher.run_interactive(headless=False, no_browser=False, stub_browser=True)
        )

    threads = [threading.Thread(target=run) for _ in range(3)]
    threads[0].start()
    deadline = time.time() + 3
    while not started and time.time() < deadline:
        time.sleep(0.05)
    for thread in threads[1:]:
        thread.start()
    time.sleep(0.2)
    health_ready.set()
    for thread in threads:
        thread.join(timeout=5)

    assert results == [0, 0, 0]
    assert started == [server_pid]
    assert stopped == []


def test_closing_windows_does_not_stop_server(isolated_runtime, monkeypatch):
    stopped: list[int] = []
    launcher.write_state({"pid": 99, "port": 8501, "userdata": str(isolated_runtime / "userdata")})
    monkeypatch.setattr(launcher, "prepare_userdata", lambda _root: isolated_runtime / "userdata")
    monkeypatch.setattr(launcher, "existing_quantdesk_server", lambda: (99, 8501))
    monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=2.0: True)
    monkeypatch.setattr(launcher, "open_app_window", lambda port: None)
    monkeypatch.setattr(launcher, "stop_server", lambda: stopped.append(1))
    monkeypatch.setattr(launcher, "stop_pid", lambda pid: stopped.append(pid))

    assert launcher.run_interactive(False, False, True) == 0
    assert launcher.run_interactive(False, False, True) == 0
    assert stopped == []


def test_stop_kills_only_verified_server(isolated_runtime, monkeypatch):
    killed: list[int] = []
    launcher.write_state({"pid": 77, "port": 8501, "userdata": str(isolated_runtime / "userdata")})
    monkeypatch.setattr(launcher, "classify_pid", lambda pid: "ours" if pid == 77 else "dead")
    monkeypatch.setattr(launcher, "is_quantdesk_server", lambda pid: pid == 77)
    monkeypatch.setattr(launcher, "listener_pid", lambda port: 77)
    monkeypatch.setattr(launcher, "pid_alive", lambda pid: True)
    monkeypatch.setattr(launcher, "server_lock_held", lambda: False)

    def fake_stop(pid):
        if launcher.classify_pid(pid) == "ours":
            killed.append(pid)
            return True
        return False

    monkeypatch.setattr(launcher, "stop_pid", fake_stop)
    launcher.stop_server()
    assert killed == [77]


def test_stale_pid_of_unrelated_process_is_never_killed(isolated_runtime, monkeypatch):
    killed: list[int] = []
    launcher.write_state({"pid": 55, "port": 8501, "userdata": str(isolated_runtime / "userdata")})
    monkeypatch.setattr(launcher, "classify_pid", lambda pid: "foreign")
    monkeypatch.setattr(launcher, "is_quantdesk_server", lambda pid: False)
    monkeypatch.setattr(launcher, "listener_pid", lambda port: 55)
    monkeypatch.setattr(launcher, "pid_alive", lambda pid: True)
    monkeypatch.setattr(launcher, "server_lock_held", lambda: False)

    def tracking_stop(pid):
        killed.append(pid)
        return False

    monkeypatch.setattr(launcher, "stop_pid", tracking_stop)
    launcher.stop_server()
    assert killed == []


def _spawn_decoy(tmp_path: Path, relative_arg: str, cwd: Path) -> subprocess.Popen:
    sleeper = tmp_path / "sleeper.py"
    sleeper.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, str(sleeper), relative_arg],
        cwd=str(cwd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_relative_app_main_decoy_in_state_is_never_killed(isolated_runtime, tmp_path):
    decoy = _spawn_decoy(tmp_path, "app_main.py", ROOT)
    try:
        launcher.write_state(
            {"pid": decoy.pid, "port": 8501, "userdata": str(isolated_runtime / "userdata")}
        )
        assert launcher.is_quantdesk_server(decoy.pid) is False
        launcher.stop_server()
        assert decoy.poll() is None
        assert launcher.existing_quantdesk_server() is None
    finally:
        decoy.kill()
        decoy.wait(timeout=5)


def test_relative_server_py_decoy_on_port_is_never_reused(isolated_runtime, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "server.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    decoy = subprocess.Popen(
        [sys.executable, "server.py"],
        cwd=str(other),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    try:
        launcher.write_state(
            {"pid": decoy.pid, "port": port, "userdata": str(isolated_runtime / "userdata")}
        )
        assert launcher.is_quantdesk_server(decoy.pid) is False
        launcher.stop_server()
        assert decoy.poll() is None
        assert launcher.existing_quantdesk_server() is None
        assert launcher.port_held_by_quantdesk(port) is False
    finally:
        sock.close()
        decoy.kill()
        decoy.wait(timeout=5)


def test_stop_failure_keeps_state_file(isolated_runtime, monkeypatch):
    launcher.write_state({"pid": 88, "port": 8501, "userdata": str(isolated_runtime / "userdata")})
    monkeypatch.setattr(launcher, "pid_alive", lambda pid: pid == 88)
    monkeypatch.setattr(launcher, "classify_pid", lambda pid: "ours" if pid == 88 else "dead")
    monkeypatch.setattr(launcher, "is_quantdesk_server", lambda pid: pid == 88)
    monkeypatch.setattr(launcher, "stop_pid", lambda pid: False)
    monkeypatch.setattr(launcher, "listener_pid", lambda port: None)
    monkeypatch.setattr(launcher, "server_lock_held", lambda: False)
    assert launcher.stop_server() is False
    assert launcher.read_state().get("pid") == 88


def _hold_lock_process(tmp_path: Path, port: int) -> subprocess.Popen:
    holder = tmp_path / "hold_lock.py"
    holder.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import socket\n"
        "from server_lock import acquire_server_lock, write_server_meta\n"
        "if not acquire_server_lock():\n"
        "    raise SystemExit(0)\n"
        "port = int(sys.argv[2])\n"
        "write_server_meta({'pid': os.getpid(), 'port': port})\n"
        "sock = socket.socket()\n"
        "sock.bind(('127.0.0.1', port))\n"
        "sock.listen(1)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    server_py = str((DESKTOP / "server.py").resolve())
    return subprocess.Popen(
        [sys.executable, str(holder), str(DESKTOP), str(port), server_py],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_deleted_or_corrupt_state_still_finds_fallback_port_server(isolated_runtime, tmp_path):
    holder = _hold_lock_process(tmp_path, 8504)
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not launcher.server_lock_held():
            time.sleep(0.05)
        assert launcher.server_lock_held()
        assert launcher.is_quantdesk_server(holder.pid)
        launcher.clear_state()
        found = launcher.existing_quantdesk_server()
        assert found is not None
        assert found[0] == holder.pid
        launcher.write_state({"pid": holder.pid, "port": 8504})
        from server_lock import meta_path

        meta_path().write_text("{not-json", encoding="utf-8")
        found_again = launcher.existing_quantdesk_server()
        assert found_again is not None
        assert found_again[0] == holder.pid
        assert launcher.stop_server() is True
        holder.wait(timeout=5)
        assert holder.poll() is not None
        assert launcher.server_lock_held() is False
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)


def test_unverifiable_recorded_pid_makes_stop_fail(isolated_runtime, monkeypatch):
    launcher.write_state({"pid": 91, "port": 8504, "userdata": str(isolated_runtime / "userdata")})
    monkeypatch.setattr(launcher, "pid_alive", lambda pid: pid == 91)
    monkeypatch.setattr(launcher, "classify_pid", lambda pid: "unverifiable")
    monkeypatch.setattr(launcher, "listener_pid", lambda port: None)
    monkeypatch.setattr(launcher, "server_lock_held", lambda: True)
    assert launcher.stop_server() is False
    assert launcher.read_state().get("pid") == 91


def test_exe_access_denied_still_matches_cmdline(isolated_runtime, monkeypatch):
    monkeypatch.setattr(launcher, "pid_alive", lambda pid: True)
    monkeypatch.setattr(launcher, "_process_exe", lambda pid: None)
    monkeypatch.setattr(
        launcher,
        "_cmdline_args",
        lambda pid: [sys.executable, str((DESKTOP / "server.py").resolve())],
    )
    monkeypatch.setattr(launcher, "_process_cwd", lambda pid: ROOT)
    assert launcher.classify_pid(42) == "ours"


def _ephemeral_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def test_substring_server_py_decoys_are_foreign_and_not_stopped(isolated_runtime, tmp_path):
    decoy_script = tmp_path / "decoy.py"
    decoy_script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    server_py = str((DESKTOP / "server.py").resolve())
    note = subprocess.Popen(
        [sys.executable, str(decoy_script), f"--note={server_py}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    bak = subprocess.Popen(
        [sys.executable, str(decoy_script), f"{server_py}.bak"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert launcher.classify_pid(note.pid) == "foreign"
        assert launcher.classify_pid(bak.pid) == "foreign"
        launcher.write_state({"pid": note.pid, "port": 8501, "userdata": str(isolated_runtime / "userdata")})
        launcher.stop_server()
        assert note.poll() is None
        launcher.write_state({"pid": bak.pid, "port": 8501, "userdata": str(isolated_runtime / "userdata")})
        launcher.stop_server()
        assert bak.poll() is None
    finally:
        for proc in (note, bak):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_rediscovered_server_rewrites_state(isolated_runtime, tmp_path, monkeypatch):
    port = _ephemeral_port()
    holder = _hold_lock_process(tmp_path, port)
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not launcher.server_lock_held():
            time.sleep(0.05)
        launcher.clear_state()
        monkeypatch.setattr(launcher, "prepare_userdata", lambda _root: isolated_runtime / "userdata")
        monkeypatch.setattr(launcher, "health_ok", lambda _port, timeout=2.0: True)
        monkeypatch.setattr(launcher, "open_app_window", lambda _port: None)
        monkeypatch.setattr(launcher, "DEFAULT_PORT", port)
        monkeypatch.setattr(launcher, "PORT_SCAN_END", port)
        assert launcher.run_interactive(True, True, True) == 0
        state = launcher.read_state()
        assert state.get("pid") == holder.pid
        assert int(state.get("port")) == port
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)


def test_two_server_lock_starts_keep_one_holder(isolated_runtime, tmp_path):
    first = _hold_lock_process(tmp_path, _ephemeral_port())
    second = None
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not launcher.server_lock_held():
            time.sleep(0.05)
        assert launcher.server_lock_held()
        second = _hold_lock_process(tmp_path, _ephemeral_port())
        second.wait(timeout=5)
        assert second.returncode == 0
        assert first.poll() is None
        assert launcher.read_state().get("pid") == first.pid
    finally:
        if first.poll() is None:
            first.kill()
            first.wait(timeout=5)
        if second is not None and second.poll() is None:
            second.kill()
            second.wait(timeout=5)


def test_port_free_does_not_use_reuseaddr(monkeypatch):
    seen = {}
    real_socket = socket.socket

    class TrackingSocket(real_socket):
        def setsockopt(self, *args, **kwargs):
            seen["setsockopt"] = args
            return super().setsockopt(*args, **kwargs)

    monkeypatch.setattr(launcher.socket, "socket", TrackingSocket)
    launcher.port_free(1)
    assert "setsockopt" not in seen
