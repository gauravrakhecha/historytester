"""Launcher startup must reuse a starting QuantDesk server instead of killing it."""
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


def test_second_launch_reuses_starting_server(isolated_runtime, monkeypatch):
    started: list[int] = []
    stopped: list[int] = []
    health_ready = threading.Event()
    server_pid = 4242

    def fake_prepare(_app_root):
        return isolated_runtime / "userdata"

    def fake_start(port, userdata, detach):
        started.append(server_pid)
        launcher.write_state({"pid": server_pid, "port": port, "userdata": str(userdata)})
        return SimpleNamespace(pid=server_pid, poll=lambda: None)

    def fake_health(port, timeout=2.0):
        return health_ready.is_set()

    def fake_existing():
        state = launcher.read_state()
        if state.get("pid") == server_pid:
            return server_pid, int(state.get("port") or 8501)
        return None

    monkeypatch.setattr(launcher, "prepare_userdata", fake_prepare)
    monkeypatch.setattr(launcher, "start_server", fake_start)
    monkeypatch.setattr(launcher, "health_ok", fake_health)
    monkeypatch.setattr(launcher, "existing_quantdesk_server", fake_existing)
    monkeypatch.setattr(launcher, "port_free", lambda port: not started)
    monkeypatch.setattr(launcher, "port_held_by_quantdesk", lambda port: bool(started))
    monkeypatch.setattr(launcher, "stop_created_server", lambda pid: stopped.append(pid))
    monkeypatch.setattr(launcher, "stop_server", lambda: stopped.append(-1))
    monkeypatch.setattr(launcher, "HEALTH_WAIT_SECONDS", 5)

    results: list[int] = []

    def run():
        results.append(launcher.run_interactive(headless=True, no_browser=True))

    first = threading.Thread(target=run)
    first.start()
    deadline = time.time() + 3
    while not started and time.time() < deadline:
        time.sleep(0.05)
    assert started == [server_pid]

    second = threading.Thread(target=run)
    second.start()
    time.sleep(0.3)
    health_ready.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert results == [0, 0]
    assert started == [server_pid]
    assert stopped == []


def test_slow_health_reuses_busy_server(isolated_runtime, monkeypatch):
    started: list[int] = []
    stopped: list[int] = []
    health_ready = threading.Event()
    server_pid = 4343
    launcher.write_state(
        {
            "pid": server_pid,
            "port": 8501,
            "userdata": str(isolated_runtime / "userdata"),
        }
    )

    monkeypatch.setattr(launcher, "prepare_userdata", lambda _root: isolated_runtime / "userdata")
    monkeypatch.setattr(
        launcher,
        "existing_quantdesk_server",
        lambda: (server_pid, 8501),
    )
    monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=2.0: health_ready.is_set())
    monkeypatch.setattr(
        launcher,
        "start_server",
        lambda *args, **kwargs: started.append(1) or SimpleNamespace(pid=1, poll=lambda: None),
    )
    monkeypatch.setattr(launcher, "stop_created_server", lambda pid: stopped.append(pid))
    monkeypatch.setattr(launcher, "stop_server", lambda: stopped.append(-1))
    monkeypatch.setattr(launcher, "HEALTH_WAIT_SECONDS", 5)

    result: list[int] = []

    def run():
        result.append(launcher.run_interactive(headless=True, no_browser=True))

    worker = threading.Thread(target=run)
    worker.start()
    time.sleep(0.4)
    health_ready.set()
    worker.join(timeout=5)

    assert result == [0]
    assert started == []
    assert stopped == []
