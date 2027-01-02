"""Desktop userdata copy-fallback must not lose keys or the DB after an unclean exit."""
from __future__ import annotations

import os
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
    """Force the launcher onto the copy fallback used when links cannot be created."""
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


def test_env_copy_fallback_survives_unclean_exit_and_relaunch(copy_fallback):
    app_root = copy_fallback / "app"
    app_root.mkdir()
    user = _prepare(app_root)

    old_env = 'UPSTOX_API_KEY="old-key"\nUPSTOX_API_SECRET="old-secret"\n'
    (user / ".env").write_text(old_env, encoding="utf-8")
    (app_root / ".env").write_text(old_env, encoding="utf-8")

    new_env = 'UPSTOX_API_KEY="new-key"\nUPSTOX_API_SECRET="new-secret"\n'
    (app_root / ".env").write_text(new_env, encoding="utf-8")
    # Unclean exit: no sync_copied_files / stop_server.

    _prepare(app_root)

    assert "new-key" in (user / ".env").read_text(encoding="utf-8")
    assert "old-key" not in (user / ".env").read_text(encoding="utf-8")
    assert "new-key" in (app_root / ".env").read_text(encoding="utf-8")


def test_db_copy_fallback_survives_unclean_exit_and_relaunch(copy_fallback):
    app_root = copy_fallback / "app"
    app_root.mkdir()
    user = _prepare(app_root)

    (user / "quantdesk_data.db").write_bytes(b"OLD-DB-BYTES")
    (app_root / "quantdesk_data.db").write_bytes(b"OLD-DB-BYTES")
    (app_root / "quantdesk_data.db").write_bytes(b"NEW-DB-BYTES-AFTER-SAVE")

    _prepare(app_root)

    assert (user / "quantdesk_data.db").read_bytes() == b"NEW-DB-BYTES-AFTER-SAVE"
    install_db = app_root / "quantdesk_data.db"
    assert install_db.exists()
    assert install_db.read_bytes() == b"NEW-DB-BYTES-AFTER-SAVE"


def test_identical_copy_can_be_replaced_without_backup_noise(copy_fallback):
    app_root = copy_fallback / "app"
    app_root.mkdir()
    user = _prepare(app_root)
    payload = 'UPSTOX_API_KEY="same"\n'
    (user / ".env").write_text(payload, encoding="utf-8")
    (app_root / ".env").write_text(payload, encoding="utf-8")

    _prepare(app_root)

    assert (user / ".env").read_text(encoding="utf-8") == payload
    backups = list(user.glob(".env.bak-*")) + list(user.glob(".env.install-bak-*"))
    assert backups == []


def test_is_link_detects_broken_symlink(tmp_path):
    target = tmp_path / "missing-target"
    link = tmp_path / "broken-link"
    link.symlink_to(target)
    assert not link.exists()
    assert userdata.is_link(link)
