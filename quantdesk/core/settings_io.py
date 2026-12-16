"""Import and export every Settings value except secrets and broker connections.

The document has four parts: the flat settings rows (capital, paths, the legacy
slippage fraction), India charges, instrument reference rows, and trading rules.
API keys, tokens, passwords and host URLs are dropped on the way out and ignored
on the way in. They are not cleared if they are already stored.
"""
from __future__ import annotations

import json

from quantdesk.core import settings_repo
from quantdesk.costs import india
from quantdesk.costs import instruments
from quantdesk.costs import trading_rules

_JSON_KEYS = (india.SETTINGS_KEY, instruments.SETTINGS_KEY, trading_rules.SETTINGS_KEY)
_CONNECTION_KEYS = {
    "upstox_api_key",
    "upstox_api_secret",
    "upstox_redirect_uri",
    "openalgo_api_key",
    "openalgo_host",
    "openalgo_host_url",
    "dhan_client_id",
    "dhan_access_token",
    "zerodha_api_key",
    "zerodha_access_token",
}
_SECRET_PARTS = ("secret", "token", "password", "api_key", "apikey", "credential", "passwd")


def is_sensitive(key: str) -> bool:
    """True for credentials, tokens and broker connection settings."""
    name = str(key or "").strip().lower()
    if name in _CONNECTION_KEYS or name in _JSON_KEYS:
        return name in _CONNECTION_KEYS or any(part in name for part in _SECRET_PARTS)
    return any(part in name for part in _SECRET_PARTS)


def _flat_settings() -> dict:
    """Saved scalar settings, without charge/rule JSON blobs and without secrets."""
    out = {}
    for key, value in settings_repo.get_all().items():
        if key in _JSON_KEYS or is_sensitive(key):
            continue
        out[key] = value
    return out


def export_all_settings() -> dict:
    return {
        "version": 1,
        "settings": _flat_settings(),
        "charges": india.load_charge_config(),
        "instruments": instruments.load_instrument_rules(),
        "trading_rules": trading_rules.load_trading_rules(),
    }


def export_all_settings_json() -> str:
    return json.dumps(export_all_settings(), indent=2)


def import_all_settings(payload) -> tuple[dict | None, list[str]]:
    """Validate every section, then save. Secrets in the file are ignored."""
    if not isinstance(payload, dict):
        return None, ["Settings import must be a JSON object."]
    errors: list[str] = []
    ignored: list[str] = []
    flat = payload.get("settings", {})
    if flat is None:
        flat = {}
    if not isinstance(flat, dict):
        errors.append("settings must be an object of key/value rows.")
        flat = {}
    clean_flat: dict[str, str] = {}
    for key, value in flat.items():
        name = str(key)
        if name in _JSON_KEYS:
            continue
        if is_sensitive(name):
            ignored.append(name)
            continue
        clean_flat[name] = "" if value is None else str(value)
    charges = payload.get("charges", india.load_charge_config())
    rules_doc = payload.get("instruments", instruments.load_instrument_rules())
    behaviour = payload.get("trading_rules", trading_rules.load_trading_rules())
    errors.extend(india.validate_charge_config(india._complete_charge_config(charges)))
    errors.extend(instruments.validate_instrument_rules(rules_doc))
    errors.extend(trading_rules.validate_trading_rules(behaviour))
    if ignored:
        errors.append(
            "Ignored secret or broker-connection keys (not imported): " + ", ".join(sorted(set(ignored))) + "."
        )
    # A note about ignored keys should not block a valid import. Split them out.
    blocking = [err for err in errors if not err.startswith("Ignored secret")]
    if blocking:
        return None, errors
    if clean_flat:
        settings_repo.save(clean_flat)
    charge_errors = india.save_charge_config(charges)
    if charge_errors:
        return None, charge_errors
    instrument_errors = instruments.save_instrument_rules(rules_doc)
    if instrument_errors:
        return None, instrument_errors
    rule_errors = trading_rules.save_trading_rules(behaviour)
    if rule_errors:
        return None, rule_errors
    return export_all_settings(), [err for err in errors if err.startswith("Ignored secret")]


def import_all_settings_json(text: str) -> tuple[dict | None, list[str]]:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        return None, [f"JSON could not be parsed: {exc}"]
    return import_all_settings(payload)
