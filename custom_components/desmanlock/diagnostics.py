"""Diagnostics support for Desman Lock.

The diagnostic download (Settings -> Devices & services -> Desman Lock ->
"Download diagnostics") is the first thing to ask for when a user reports wrong
state, so it has to be useful without leaking anything personal: the raw cloud
payload carries the account phone number, the account password and access
tokens, and the coordinator keeps a page of entry records.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .const import CONF_PHONE

TO_REDACT = {
    CONF_PASSWORD,
    CONF_PHONE,
    "password",
    "phone",
    "mobile",
    "token",
    "accessToken",
    "access_token",
    "refreshToken",
    "iotToken",
    "sessionId",
    "openId",
    "openid",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for one config entry."""
    coordinator = getattr(entry, "runtime_data", None)
    diagnostics: dict[str, Any] = {
        "entry": {
            "version": entry.version,
            "title": entry.title,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
    }
    if coordinator is None:
        # The entry failed to load: the entry block is all there is to report.
        diagnostics["coordinator"] = None
        return diagnostics

    diagnostics["coordinator"] = coordinator.diagnostics_summary()
    diagnostics["bluetooth"] = coordinator.bluetooth.diagnostics()
    diagnostics["data"] = async_redact_data(coordinator.data or {}, TO_REDACT)
    return diagnostics
