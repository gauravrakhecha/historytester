"""Desktop userdata copy-fallback and one-time DB migration."""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = ROOT / "desktop"
if str(DESKTOP) not in sys.path:
    sys.path.insert(0, str(DESKTOP))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import userdata  # noqa: E402


@pytest.fixture()
def copy_fallback(monkeypatch, tmp_path):
    real_symlink = os.symlink

    def fail_link(*_args, **_kwargs):
        raise OSError("hard links disabled for test")

    def selective_symlink(src, dst, target_is_directory=False):
        if not target_is_directory:
            raise OSError("file symlinks disabled for test")
        return real_symlink(src, dst, target_is_directory=True)

    monkeypatch.setattr(os, "link", fail_link)
    monkeypatch.setattr(os, "symlink", selective_symlink)
    monkeypatch.setenv("QUANTDESK_USERDATA", str(tmp_path / "userdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    return tmp_path


def _prepare(app_root: Path) -> Path:
    return userdata.prepare_userdata(app_root)


def _make_wal_db(path: Path, note: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?)", ("note", note))
    conn.commit()
    return conn


def test_env_copy_fallback_survives_unclean_exit_and_relaunch(copy_fallback):
    app_root = copy_fallback / "app"
    app_root.mkdir()
    user = _prepare(app_root)

    old_env = 'UPSTOX_API_KEY="old-key"\nUPSTOX_API_SECRET="old-secret"\n'
    (user / ".env").write_text(old_env, encoding="utf-8")
    (app_root / ".env").write_text(old_env, encoding="utf-8")

    new_env = 'UPSTOX_API_KEY="new-key"\nUPSTOX_API_SECRET="new-secret"\n'
    (app_root / ".env").write_text(new_env, encoding="utf-8")

    _prepare(app_root)

    assert "new-key" in (user / ".env").read_text(encoding="utf-8")
    assert "old-key" not in (user / ".env").read_text(encoding="utf-8")
    backups = list((user / "backups").glob(".env.bak-*"))
    assert len(backups) == 1
    _prepare(app_root)
    backups_again = list((user / "backups").glob(".env.bak-*"))
    assert len(backups_again) == 1


def test_wal_only_row_survives_one_time_migration(copy_fallback):
    app_root = copy_fallback / "app"
    app_root.mkdir()
    user = copy_fallback / "userdata"
    user.mkdir()
    install_db = app_root / "quantdesk_data.db"
    holder = _make_wal_db(install_db, "wal-row")
    try:
        _prepare(app_root)
        dest = sqlite3.connect(str(user / "quantdesk_data.db"))
        try:
            value = dest.execute("SELECT value FROM settings WHERE key='note'").fetchone()[0]
        finally:
            dest.close()
        assert value == "wal-row"
        assert not install_db.exists()
        migrated = list(app_root.glob("quantdesk_data.db.migrated-*"))
        assert len(migrated) == 1
    finally:
        holder.close()


def test_failed_migration_keeps_install_db(copy_fallback, monkeypatch):
    app_root = copy_fallback / "app"
    app_root.mkdir()
    install_db = app_root / "quantdesk_data.db"
    holder = _make_wal_db(install_db, "keep-me")
    try:
        def boom(*_args, **_kwargs):
            raise sqlite3.Error("backup failed")

        monkeypatch.setattr(userdata, "_sqlite_backup", boom)
        with pytest.raises(sqlite3.Error):
            userdata.migrate_install_db_once(app_root, copy_fallback / "userdata")
        assert install_db.exists()
        assert not list(app_root.glob("quantdesk_data.db.migrated-*"))
        conn = sqlite3.connect(str(install_db))
        try:
            value = conn.execute("SELECT value FROM settings WHERE key='note'").fetchone()[0]
        finally:
            conn.close()
        assert value == "keep-me"
    finally:
        holder.close()


def test_existing_user_db_is_left_alone(copy_fallback):
    app_root = copy_fallback / "app"
    app_root.mkdir()
    user = _prepare(app_root)
    (user / "quantdesk_data.db").write_bytes(b"USER-DB")
    (app_root / "quantdesk_data.db").write_bytes(b"INSTALL-DB")
    _prepare(app_root)
    assert (user / "quantdesk_data.db").read_bytes() == b"USER-DB"
    assert (app_root / "quantdesk_data.db").read_bytes() == b"INSTALL-DB"


def test_is_link_detects_broken_symlink(tmp_path):
    target = tmp_path / "missing-target"
    link = tmp_path / "broken-link"
    link.symlink_to(target)
    assert not link.exists()
    assert userdata.is_link(link)
