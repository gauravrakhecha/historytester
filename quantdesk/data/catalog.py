"""
quantdesk.data.catalog — Data Coverage Catalog, incremental top-up, and ZIP export.

Summarises what OHLCV datasets exist in ``downloads_log`` and on disk, re-fetches
only the trailing incremental window (with a configurable lookback guard so
provisional intraday/same-day bars fetched before NSE close are overwritten
cleanly), and bundles selected files into an in-memory ZIP archive.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from quantdesk.brokers.downloader import run_async_download
from quantdesk.config import DEFAULT_DATA_DIR
from quantdesk.core import db
from quantdesk.core.logging import get_logger
from quantdesk.data.loader import clear_cache, load_ohlcv, normalize_timestamps
from quantdesk.data.quality import effective_holidays, validate
from quantdesk.data.resample import resample_dataframe
from quantdesk.data.saver import primary_path, save_frame

log = get_logger("data.catalog")

_BASE_CATALOG_COLS = [
    "broker",
    "symbol",
    "instrument_key",
    "interval",
    "logged_start",
    "logged_end",
    "actual_start",
    "actual_end",
    "bars",
    "file_exists",
    "size_kb",
    "file_path",
    "downloaded_at",
    "corp_actions",
    "empty_days",
]

_INTERVAL_RE = re.compile(r"^(\d+)\s*(?:minute|minutes|min|m)$", re.IGNORECASE)


def _coerce_date(value: Any) -> date | None:
    """Parse a date / datetime / Timestamp / ISO string into ``datetime.date``."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.date()
    text = str(value).strip()
    if not text or text.lower() in ("none", "nan", "nat"):
        return None
    try:
        ts = pd.to_datetime(text, errors="coerce")
        return None if pd.isna(ts) else ts.date()
    except Exception:  # noqa: BLE001
        return None


def _parse_interval(interval_raw: str) -> tuple[str, int | None, str]:
    """Map stored interval labels (e.g. ``1Minute``, ``15 Minute``, ``Day``) to
    ``(download_interval, resample_minutes, save_label)``.

    ``15 Minute`` (master downloader) and ``15Minute`` (top-up) share one label.
    """
    raw = str(interval_raw or "Day").strip()
    low = raw.lower().replace(" ", "")
    if low in ("day", "1d", "d", "daily"):
        return "Day", None, "Day"
    if low in ("1minute", "1min", "1m"):
        return "1 Minute", None, "1Minute"
    m = _INTERVAL_RE.match(raw)
    if m:
        minutes = int(m.group(1))
        if minutes <= 1:
            return "1 Minute", None, "1Minute"
        return "1 Minute", minutes, f"{minutes}Minute"
    return raw, None, raw.replace(" ", "")


def canonical_interval_label(interval_raw: str) -> str:
    """One label per timeframe: ``15 Minute``, ``15Minute`` and ``15Min`` → ``15Minute``."""
    _download, _minutes, save_label = _parse_interval(interval_raw)
    return save_label


def dataset_choice_label(row) -> str:
    """Stable per-dataset label: symbol, interval, broker, and file."""
    get = row.get if hasattr(row, "get") else (lambda k, d=None: d)
    return (
        f"{get('symbol', '')} | {get('interval', '')} | {get('broker', '')} | {get('file_path', '')}"
    )


_CORP_COLS = ("Dividend", "Rights_Premium")
_RANGE_NAME_RE = re.compile(
    r"^(?P<prefix>.+)_(?P<start>\d{4}-\d{2}-\d{2})(?:_to_(?P<end_to>\d{4}-\d{2}-\d{2})|_(?P<end>\d{4}-\d{2}-\d{2}))$"
)


def rename_range_filename(path, new_start, new_end) -> Path:
    """Replace the date range in a dataset filename, keeping ``_to_`` when it was used.

    ``RELIANCE_1Min_2026-11-30_to_2026-12-04`` and
    ``RELIANCE_1Minute_2026-10-01_2026-12-07`` both update. Names without a
    trailing date range are left unchanged.
    """
    p = Path(path)
    match = _RANGE_NAME_RE.match(p.stem)
    if not match:
        return p
    prefix = match.group("prefix")
    if match.group("end_to"):
        stem = f"{prefix}_{new_start}_to_{new_end}"
    else:
        stem = f"{prefix}_{new_start}_{new_end}"
    return p.with_name(stem + p.suffix)


def build_catalog_df(include_quality: bool = False) -> pd.DataFrame:
    """Build a deduplicated coverage catalog across ``downloads_log`` and disk.

    Deduplicates to the latest row per ``(broker, symbol, interval)``, inspects
    file existence and size in KB, reads actual bar count and date bounds via
    :func:`quantdesk.data.loader.load_ohlcv`, and optionally computes
    ``quality_score`` and ``missing_days`` via :func:`quantdesk.data.quality.validate`.
    """
    cols = list(_BASE_CATALOG_COLS)
    if include_quality:
        cols.extend(["quality_score", "missing_days"])

    hist = db.get_download_history()
    if hist is None or hist.empty:
        return pd.DataFrame(columns=cols)

    work = hist.copy()
    for key_col in ("broker", "symbol", "interval"):
        if key_col not in work.columns:
            work[key_col] = ""
        work[key_col] = work[key_col].fillna("").astype(str)
    work["interval"] = work["interval"].map(canonical_interval_label)

    sort_cols = [c for c in ("downloaded_at", "id") if c in work.columns]
    if sort_cols:
        work = work.sort_values(sort_cols, ascending=False, na_position="last")

    if "file_path" in work.columns:
        work["file_path"] = work["file_path"].fillna("").astype(str).str.strip()
        with_file = work[work["file_path"] != ""]
        without_file = work[work["file_path"] == ""]
        with_file = with_file.drop_duplicates(subset=["file_path"], keep="first")
        work = pd.concat([with_file, without_file], ignore_index=True)
        if sort_cols:
            work = work.sort_values(sort_cols, ascending=False, na_position="last")

    dedup = work.drop_duplicates(subset=["broker", "symbol", "interval"], keep="first")

    rows: list[dict[str, Any]] = []
    for _, r in dedup.iterrows():
        file_path = str(r.get("file_path") or "").strip()
        p = Path(file_path) if file_path else None
        exists = bool(p is not None and p.is_file())
        size_kb = round(p.stat().st_size / 1024.0, 2) if exists else 0.0

        bars = 0
        actual_start: date | None = None
        actual_end: date | None = None
        quality_score: float | None = None
        missing_days: int | None = None

        if exists:
            try:
                df = load_ohlcv(file_path)
                bars = int(len(df))
                if not df.empty and "Timestamp" in df.columns:
                    ts = pd.to_datetime(df["Timestamp"], errors="coerce").dropna()
                    if not ts.empty:
                        actual_start = ts.min().date()
                        actual_end = ts.max().date()
                if include_quality:
                    q = validate(df, interval=r.get("interval"))
                    quality_score = q.get("quality_score")
                    missing_days = q.get("missing_trading_days")
            except Exception as exc:  # noqa: BLE001
                log.warning("Catalog failed reading %s: %s", file_path, exc)
                if include_quality:
                    quality_score = 0.0
                    missing_days = 0

        entry: dict[str, Any] = {
            "broker": r.get("broker", ""),
            "symbol": r.get("symbol", ""),
            "instrument_key": str(r.get("instrument_key") or ""),
            "interval": r.get("interval", ""),
            "logged_start": r.get("start_date"),
            "logged_end": r.get("end_date"),
            "actual_start": actual_start,
            "actual_end": actual_end,
            "bars": bars,
            "file_exists": exists,
            "size_kb": size_kb,
            "file_path": file_path,
            "downloaded_at": r.get("downloaded_at"),
            "corp_actions": r.get("corp_actions"),
            "empty_days": r.get("empty_days"),
        }
        if include_quality:
            entry["quality_score"] = quality_score
            entry["missing_days"] = missing_days
        rows.append(entry)

    out = pd.DataFrame(rows, columns=cols)
    if not out.empty:
        out = out.sort_values(["symbol", "interval", "broker"]).reset_index(drop=True)
    return out


def compute_incremental_range(
    actual_end_date,
    target_end_date,
    lookback_guard_days: int = 2,
) -> tuple[date, date]:
    """Return ``(start_date, target_end_date)`` rewinding by ``lookback_guard_days``.

    Rewinds ``max_guard_start = min(target_end_date, actual_end_date - timedelta(days=lookback_guard_days))``
    so incomplete same-day provisional bars fetched before NSE close (15:35 IST)
    are cleanly re-fetched and overwritten on top-up.
    """
    target_end = _coerce_date(target_end_date) or date.today()
    actual_end = _coerce_date(actual_end_date)
    guard = max(0, int(lookback_guard_days))

    if actual_end is None:
        return target_end - timedelta(days=guard), target_end

    max_guard_start = min(target_end, actual_end - timedelta(days=guard))
    return max_guard_start, target_end


def _parse_empty_days(value) -> set[date]:
    if value is None:
        return set()
    try:
        if pd.isna(value):
            return set()
    except Exception:  # noqa: BLE001
        pass
    text = str(value).strip()
    if not text or text.lower() in ("none", "nan"):
        return set()
    out: set[date] = set()
    for part in text.split(","):
        day = _coerce_date(part.strip())
        if day is not None:
            out.add(day)
    return out


def _format_empty_days(days: set[date]) -> str:
    return ",".join(d.isoformat() for d in sorted(days))


def _as_bool_flag(value) -> bool | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:  # noqa: BLE001
        pass
    if isinstance(value, str) and value.strip().lower() in ("", "none", "nan"):
        return None
    try:
        return bool(int(float(value)))
    except (TypeError, ValueError):
        return None


def _persisted_dataset_state(path: str, cat: dict) -> tuple[set[date], bool | None]:
    """Empty days and corp-action flag from the catalog row, filled in from the log."""
    empty = _parse_empty_days(cat.get("empty_days"))
    corp = _as_bool_flag(cat.get("corp_actions"))
    if not path:
        return empty, corp
    try:
        db.init_db()
        with db.connect() as conn:
            row = conn.execute(
                """SELECT corp_actions, empty_days FROM downloads_log
                   WHERE file_path = ? ORDER BY id DESC LIMIT 1""",
                (path,),
            ).fetchone()
    except Exception:  # noqa: BLE001
        return empty, corp
    if not row:
        return empty, corp
    if corp is None:
        corp = _as_bool_flag(row[0])
    empty |= _parse_empty_days(row[1])
    return empty, corp


def _file_has_corp_cash(df: pd.DataFrame) -> bool:
    if df is None or df.empty:
        return False
    for col in _CORP_COLS:
        if col not in df.columns:
            continue
        values = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
        if float(values.abs().sum()) > 0:
            return True
    return False


def _align_corp_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure Dividend / Rights_Premium exist and missing values are 0, not NaN."""
    if df is None or df.empty:
        return df
    out = df.copy()
    for col in _CORP_COLS:
        if col not in out.columns:
            out[col] = 0.0
        else:
            out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0.0)
    return out


def merge_ohlcv_frames(existing: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Merge bars on Timestamp. A new row must not blank a stored dividend or rights value."""
    if existing is None or existing.empty:
        return _align_corp_columns(new) if new is not None and not new.empty else existing
    if new is None or new.empty:
        return _align_corp_columns(existing)
    old = _align_corp_columns(existing)
    fresh = _align_corp_columns(new)
    old_i = old.drop_duplicates(subset=["Timestamp"], keep="last").set_index("Timestamp")
    new_i = fresh.drop_duplicates(subset=["Timestamp"], keep="last").set_index("Timestamp")
    overlap = new_i.index.intersection(old_i.index)
    for col in _CORP_COLS:
        old_vals = old_i.loc[overlap, col]
        new_vals = new_i.loc[overlap, col]
        keep_old = (old_vals.fillna(0.0) != 0) & (new_vals.fillna(0.0) == 0)
        if bool(keep_old.any()):
            new_i.loc[overlap[keep_old.to_numpy()], col] = old_vals[keep_old]
    merged = pd.concat([old_i.reset_index(), new_i.reset_index()], ignore_index=True)
    merged["Timestamp"] = normalize_timestamps(merged["Timestamp"])
    merged = merged.dropna(subset=["Timestamp"])
    merged = merged.drop_duplicates(subset=["Timestamp"], keep="last")
    merged = merged.sort_values("Timestamp").reset_index(drop=True)
    return _align_corp_columns(merged)


def _confirmed_empty_days(start, end, bars: pd.DataFrame, failed_ranges) -> set[date]:
    """Trading days inside a successful fetch that came back with no candles."""
    start_d, end_d = _coerce_date(start), _coerce_date(end)
    if start_d is None or end_d is None or end_d < start_d:
        return set()
    failed: set[date] = set()
    for span in failed_ranges or []:
        try:
            a, b = span
        except (TypeError, ValueError):
            continue
        left, right = _coerce_date(a), _coerce_date(b)
        if left is None or right is None:
            continue
        if right < left:
            left, right = right, left
        day = left
        while day <= right:
            failed.add(day)
            day += timedelta(days=1)
    present: set[date] = set()
    if bars is not None and not bars.empty and "Timestamp" in bars.columns:
        present = set(pd.to_datetime(bars["Timestamp"], errors="coerce").dropna().dt.date)
    holidays = effective_holidays()
    empty: set[date] = set()
    for stamp in pd.bdate_range(start_d, end_d):
        day = stamp.date()
        if day in holidays or day in failed or day in present:
            continue
        empty.add(day)
    return empty


def first_missing_trading_day(df: pd.DataFrame, target_end, known_empty=None) -> date | None:
    """First weekday (not an NSE holiday) between the file's first and ``target_end`` with no bar.

    Weekends are not trading days. A day that already has any candle — including a
    partial session or a closing-auction bar — is covered. ``known_empty`` holds
    dates that were fetched and returned no data, so they are not requested again
    on every top-up. The lookback guard still refreshes the recent tail.
    """
    if df is None or df.empty or "Timestamp" not in getattr(df, "columns", []):
        return None
    ts = pd.to_datetime(df["Timestamp"], errors="coerce").dropna()
    if ts.empty:
        return None
    present = set(ts.dt.date)
    remembered = set(known_empty or ())
    end = _coerce_date(target_end) or date.today()
    first = min(present)
    if end < first:
        return None
    holidays = effective_holidays()
    for stamp in pd.bdate_range(first, end):
        day = stamp.date()
        if day in holidays or day in remembered or day in present:
            continue
        return day
    return None


def _retire_replaced_files(old_path: str, new_path: Path) -> None:
    """Remove the previous parquet/csv once the renamed file is in place."""
    if not old_path:
        return
    old = Path(old_path)
    try:
        if old.resolve() == new_path.resolve():
            return
    except OSError:
        return
    for suffix in (".parquet", ".csv"):
        candidate = old.with_suffix(suffix)
        replacement = new_path.with_suffix(suffix)
        try:
            if candidate.is_file() and candidate.resolve() != replacement.resolve():
                candidate.unlink()
        except OSError as exc:  # noqa: BLE001
            log.warning("Could not remove replaced file %s: %s", candidate, exc)


def top_up_entry(
    catalog_row: dict,
    target_end_date,
    auth_dict: dict,
    row_meta: dict | None = None,
    parquet_dir: str | None = None,
    csv_dir: str | None = None,
    apply_corp_actions: bool | None = None,
    progress_cb=None,
) -> dict:
    """Incrementally top up one catalog entry through ``target_end_date``.

    Uses the dataset's own broker. Corporate-action adjustment is reused from the
    download log (or from cash columns already in the file) rather than the
    current page checkbox. Overlapping bars keep a non-zero Dividend /
    Rights_Premium already stored. The file is renamed when its date range
    changes, and the log row is updated instead of inserted again.
    """
    cat = dict(catalog_row) if catalog_row is not None else {}
    auth = dict(auth_dict or {})

    symbol = str(cat.get("symbol") or "").strip()
    interval_raw = str(cat.get("interval") or "Day").strip()
    entry_broker = str(cat.get("broker") or "").strip()
    auth_broker = str(auth.get("broker") or "").strip()
    instrument_key = str(cat.get("instrument_key") or "").strip()
    existing_path = str(cat.get("file_path") or "").strip()
    download_interval, resample_minutes, save_label = _parse_interval(interval_raw)

    def _base_result(**extra) -> dict:
        out = {
            "symbol": symbol,
            "interval": save_label,
            "broker": entry_broker or auth_broker,
            "added_rows": 0,
            "total_rows": 0,
            "file_path": existing_path,
            "complete": False,
            "failed_ranges": [],
            "skipped": False,
            "message": "",
        }
        out.update(extra)
        return out

    if entry_broker and auth_broker and entry_broker.lower() != auth_broker.lower():
        message = (
            f"Skipped {symbol} {save_label}: this dataset belongs to {entry_broker}, "
            f"but {auth_broker} is the connected broker. Connect {entry_broker} to top it up."
        )
        log.info(message)
        return _base_result(skipped=True, message=message, complete=False)

    broker = entry_broker or auth_broker or "Upstox"

    existing_df = pd.DataFrame()
    if existing_path and Path(existing_path).is_file():
        try:
            existing_df = load_ohlcv(existing_path)
            if not existing_df.empty and "Timestamp" in existing_df.columns:
                existing_df["Timestamp"] = normalize_timestamps(existing_df["Timestamp"])
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not read existing file %s during top-up: %s", existing_path, exc)
            existing_df = pd.DataFrame()

    actual_end = (
        _coerce_date(cat.get("actual_end"))
        or _coerce_date(cat.get("logged_end"))
        or _coerce_date(cat.get("end_date"))
    )
    if actual_end is None and not existing_df.empty and "Timestamp" in existing_df.columns:
        ts_valid = existing_df["Timestamp"].dropna()
        if not ts_valid.empty:
            actual_end = ts_valid.max().date()

    remembered_empty, stored_corp = _persisted_dataset_state(existing_path, cat)
    file_has_corp = _file_has_corp_cash(existing_df)
    if apply_corp_actions is None:
        apply_corp_actions = bool(stored_corp) or file_has_corp
    elif stored_corp or file_has_corp:
        # A dataset that was adjusted stays adjusted. The Data Hub checkbox defaults
        # to False and must not strip dividends on the next top-up.
        apply_corp_actions = True

    target_end = _coerce_date(target_end_date) or date.today()
    inc_start, inc_end = compute_incremental_range(actual_end, target_end)
    # An interior hole (failed chunk) is not visible in actual_end. Rewind to it
    # so the next top-up refills the gap. Days already fetched with no bars are
    # remembered and are not pulled back in forever.
    hole = first_missing_trading_day(existing_df, inc_end, known_empty=remembered_empty)
    if hole is not None and hole < inc_start:
        inc_start = hole

    row = dict(row_meta) if row_meta else {}
    row.setdefault("tradingsymbol", symbol)
    row.setdefault("symbol", symbol)
    if instrument_key:
        row.setdefault("instrument_key", instrument_key)
    else:
        row.setdefault("instrument_key", symbol)

    result = run_async_download(
        broker,
        row,
        download_interval,
        inc_start,
        inc_end,
        auth,
        progress_cb=progress_cb,
        apply_corp_actions=apply_corp_actions,
    )

    new_df = result.df.copy() if result.df is not None else pd.DataFrame()
    if resample_minutes is not None and not new_df.empty:
        new_df = resample_dataframe(new_df, resample_minutes)
    if not new_df.empty and "Timestamp" in new_df.columns:
        new_df["Timestamp"] = normalize_timestamps(new_df["Timestamp"])

    prev_rows = int(len(existing_df))
    confirmed_empty = _confirmed_empty_days(inc_start, inc_end, new_df, result.failed_ranges)

    if new_df.empty:
        remembered_empty |= confirmed_empty
        if existing_path:
            db.upsert_download(
                broker, symbol, instrument_key or symbol, save_label,
                cat.get("logged_start") or cat.get("start_date") or inc_start,
                cat.get("logged_end") or cat.get("end_date") or actual_end or inc_end,
                existing_path,
                corp_actions=1 if apply_corp_actions else 0,
                empty_days=_format_empty_days(remembered_empty),
                match_paths=[existing_path],
                insert_if_missing=False,
            )
        return _base_result(
            broker=broker,
            total_rows=prev_rows,
            complete=bool(result.complete),
            failed_ranges=list(result.failed_ranges),
            message="" if result.complete else "No new rows; download was incomplete.",
        )

    merged = merge_ohlcv_frames(existing_df, new_df)
    present_days = set(pd.to_datetime(merged["Timestamp"], errors="coerce").dropna().dt.date)
    remembered_empty = (remembered_empty | confirmed_empty) - present_days

    total_rows = int(len(merged))
    added_rows = max(0, total_rows - prev_rows)

    actual_from = merged["Timestamp"].min().date()
    actual_to = merged["Timestamp"].max().date()
    safe_sym = symbol.replace(" ", "_") or "instrument"

    if existing_path and Path(existing_path).parent.exists():
        current = Path(existing_path).with_suffix(".parquet")
        target_pq = rename_range_filename(current, actual_from, actual_to)
        base_dir = parquet_dir or str(target_pq.parent)
    else:
        root_dir = Path(parquet_dir or DEFAULT_DATA_DIR)
        target_pq = root_dir / safe_sym / save_label / f"{safe_sym}_{save_label}_{actual_from}_{actual_to}.parquet"
        base_dir = str(root_dir)

    written = save_frame(merged, str(target_pq), base_dir=base_dir, csv_dir=csv_dir)
    saved_path = primary_path(written, str(target_pq))
    _retire_replaced_files(existing_path, Path(saved_path))
    clear_cache()

    db.upsert_download(
        broker,
        symbol,
        row.get("instrument_key", symbol),
        save_label,
        actual_from,
        actual_to,
        saved_path,
        corp_actions=1 if (apply_corp_actions or _file_has_corp_cash(merged)) else 0,
        empty_days=_format_empty_days(remembered_empty),
        match_paths=[existing_path, saved_path],
        # Update an existing row when the top-up only refreshes bars. Insert once
        # when this file was never logged, including when the only new fact is an
        # empty trading day, so that memory is not lost.
        insert_if_missing=True,
    )

    return _base_result(
        broker=broker,
        added_rows=added_rows,
        total_rows=total_rows,
        file_path=saved_path,
        complete=bool(result.complete),
        failed_ranges=list(result.failed_ranges),
        message="",
    )


def export_catalog_zip(file_paths: list[str]) -> bytes:
    """Bundle existing valid files into an in-memory deflated ZIP archive."""
    buf = io.BytesIO()
    seen_names: set[str] = set()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, fp in enumerate(file_paths or []):
            if not fp:
                continue
            p = Path(str(fp))
            if not p.is_file():
                continue
            arcname = p.name
            if arcname in seen_names:
                arcname = f"{p.parent.name}_{p.name}"
            if arcname in seen_names:
                arcname = f"{idx}_{p.name}"
            seen_names.add(arcname)
            zf.write(p, arcname=arcname)
    return buf.getvalue()
