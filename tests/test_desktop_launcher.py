"""Launcher lifecycle: one background server, Stop only kills a verified PID."""
from __future__ import annotations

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
    monkeypatch.setattr(launcher, "is_quantdesk_server", lambda pid: pid == 77)
    monkeypatch.setattr(launcher, "listener_pid", lambda port: 77)
    monkeypatch.setattr(launcher, "pid_alive", lambda pid: True)

    def fake_stop(pid):
        if launcher.is_quantdesk_server(pid):
            killed.append(pid)

    monkeypatch.setattr(launcher, "stop_pid", fake_stop)
    launcher.stop_server()
    assert killed == [77]


def test_stale_pid_of_unrelated_process_is_never_killed(isolated_runtime, monkeypatch):
    killed: list[int] = []
    launcher.write_state({"pid": 55, "port": 8501, "userdata": str(isolated_runtime / "userdata")})
    monkeypatch.setattr(launcher, "is_quantdesk_server", lambda pid: False)
    monkeypatch.setattr(launcher, "listener_pid", lambda port: 55)
    monkeypatch.setattr(launcher, "pid_alive", lambda pid: True)

    real_stop = launcher.stop_pid

    def tracking_stop(pid):
        if pid and launcher.is_quantdesk_server(pid):
            killed.append(pid)
        else:
            real_stop(pid)

    monkeypatch.setattr(launcher, "stop_pid", tracking_stop)
    launcher.stop_server()
    assert killed == []
