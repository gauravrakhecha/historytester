"""Independent QuantDesk Streamlit process with optional idle shutdown.

Runs Streamlit in this process so the wrapper can read Streamlit's active
session count. If that count is unavailable, idle shutdown is skipped.
The process holds an exclusive lock for its whole life so only one server
can run.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

DESKTOP_DIR = Path(__file__).resolve().parent
APP_ROOT = DESKTOP_DIR.parent
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

from server_lock import acquire_server_lock, write_server_meta  # noqa: E402

IDLE_SECONDS = 30 * 60
POLL_SECONDS = 15


def _session_count() -> int | None:
    try:
        from streamlit.runtime import Runtime

        if not Runtime.exists():
            return None
        return int(Runtime.instance()._session_mgr.num_active_sessions())
    except Exception:
        return None


def _idle_watch() -> None:
    idle_since = None
    saw_runtime = False
    while True:
        time.sleep(POLL_SECONDS)
        count = _session_count()
        if count is None:
            if saw_runtime:
                return
            continue
        saw_runtime = True
        if count > 0:
            idle_since = None
            continue
        idle_since = idle_since or time.time()
        if time.time() - idle_since >= IDLE_SECONDS:
            os._exit(0)


def main() -> None:
    if not acquire_server_lock():
        raise SystemExit(0)
    port = os.environ.get("QUANTDESK_PORT", "8501")
    write_server_meta(
        {
            "pid": os.getpid(),
            "port": int(port),
            "userdata": os.environ.get("QUANTDESK_USERDATA", ""),
        }
    )
    sys.argv = [
        "streamlit",
        "run",
        str(APP_ROOT / "app_main.py"),
        "--server.headless=true",
        "--server.address=127.0.0.1",
        f"--server.port={port}",
        "--browser.gatherUsageStats=false",
        "--server.fileWatcherType=none",
    ]
    watcher = threading.Thread(target=_idle_watch, name="quantdesk-idle", daemon=True)
    watcher.start()
    from streamlit.web import cli as stcli

    stcli.main()


if __name__ == "__main__":
    main()
