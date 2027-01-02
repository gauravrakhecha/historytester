"""Insert a tiny synthetic dataset so verify_app.py can click Run Backtest.

Used only by the Windows installer smoke test. Does not ship user data.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

APP_ROOT = Path(os.environ.get("QUANTDESK_APP_ROOT", Path(__file__).resolve().parent.parent))
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from quantdesk.core.db import connect, init_db  # noqa: E402


def _weekdays(count: int) -> list[datetime]:
    days: list[datetime] = []
    cursor = datetime(2024, 1, 2, 15, 30)
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def main() -> None:
    data_dir = Path(os.environ["QUANTDESK_DATA_DIR"])
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "SMOKE_1day.csv"
    rows = ["Timestamp,Open,High,Low,Close,Volume"]
    price = 100.0
    for i, ts in enumerate(_weekdays(180)):
        price = price + (1.5 if i % 7 < 4 else -1.1)
        high = price + 1.2
        low = price - 1.1
        open_ = price - 0.3
        close = price
        rows.append(
            f"{ts:%Y-%m-%d %H:%M:%S},{open_:.2f},{high:.2f},{low:.2f},{close:.2f},{100000 + i}"
        )
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    init_db()
    with connect() as conn:
        conn.execute(
            """INSERT INTO downloads_log
               (broker, symbol, instrument_key, interval, start_date, end_date, file_path)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("smoke", "SMOKE", "SMOKE", "1day", "2024-01-02", "2024-09-10", str(path)),
        )
    print(path)


if __name__ == "__main__":
    main()
