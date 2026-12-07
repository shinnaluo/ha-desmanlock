"""Guard the wiring between the manifest, the platforms and Home Assistant."""

from __future__ import annotations

import json
import pathlib
import re
import sys

from homeassistant.components.event import EventEntity
from homeassistant.helpers.restore_state import RestoreEntity

from custom_components.desmanlock import const
from custom_components.desmanlock.diagnostics import TO_REDACT

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "desmanlock"


def test_every_platform_has_a_module():
    for platform in const.PLATFORMS:
        assert (COMPONENT / f"{platform}.py").is_file(), f"PLATFORMS lists {platform} without a module"


def test_manifest_version_is_semver_and_matches_hacs():
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))

    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert hacs["name"] == manifest["name"]


def test_tests_do_not_import_the_integration_init():
    # conftest registers the packages without executing __init__, which is what
    # keeps `pip install -r requirements-test.txt` enough for CI.
    import custom_components.desmanlock.helpers  # noqa: F401

    assert "custom_components.desmanlock.coordinator" not in sys.modules


def test_event_entity_keeps_home_assistant_restore_support():
    # HA restores the last event in EventEntity.async_internal_added_to_hass via
    # extra_restore_state_data, so the entity must keep inheriting EventEntity
    # (and must not re-implement the state on its own).
    source = (COMPONENT / "event.py").read_text(encoding="utf-8")

    assert issubclass(EventEntity, RestoreEntity)
    assert "extra_restore_state_data" in EventEntity.__dict__
    assert "class DesmanLockUnlockEvent(DesmanLockEntity, EventEntity):" in source


def test_minimum_home_assistant_matches_the_newest_api_in_use():
    # OptionsFlowWithReload only exists since HA 2025.8. Claiming an older floor
    # in hacs.json lets HACS install the integration on a core that cannot even
    # import config_flow ("cannot import name OptionsFlowWithReload").
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    floor = tuple(int(part) for part in hacs["homeassistant"].split("."))
    config_flow = (COMPONENT / "config_flow.py").read_text(encoding="utf-8")

    if "OptionsFlowWithReload" in config_flow:
        assert floor >= (2025, 8)


def test_diagnostics_redacts_credentials():
    assert const.CONF_PHONE in TO_REDACT
    assert "password" in TO_REDACT
    assert {"token", "accessToken", "sessionId"} <= TO_REDACT


def test_ble_lookup_scans_when_home_assistant_has_no_cached_device():
    # A sleeping lock is usually in neither the known-device cache nor the
    # advertisement cache, so an active scan must be reachable while running
    # inside Home Assistant (not only when hass is None).
    source = (COMPONENT / "bluetooth.py").read_text(encoding="utf-8")

    assert "ble_device is None and self._hass is None" not in source
    assert "ble_device = await async_find_desman_device(lock_mac)" in source


def test_failed_unlock_drops_the_cached_ble_connection():
    # A rejection in the middle of the exchange must not leave a dead client in
    # self._client, otherwise every later press reuses a connection the lock
    # already dropped.
    source = (COMPONENT / "bluetooth.py").read_text(encoding="utf-8")

    assert "await self._async_reset_connection()" in source
    assert "client, self._client = self._client, None" in source


def test_unlock_hold_is_clamped_to_the_options_range():
    source = (COMPONENT / "coordinator.py").read_text(encoding="utf-8")

    assert "min(MAX_UNLOCK_HOLD_SECONDS, max(0, int(unlock_hold_seconds)))" in source


def test_poll_fetches_lock_list_and_detail_concurrently():
    # Three serial round trips per poll was the old shape: list -> detail ->
    # secondary batch. The first two are independent, so they must be gathered.
    source = (COMPONENT / "coordinator.py").read_text(encoding="utf-8")

    assert "locks_result, detail_result = await asyncio.gather(" in source
    assert "self.api.async_lock_list()," in source
    assert "self.api.async_lock_detail(lock_id)," in source
    assert "locks = await self.api.async_lock_list()" not in source


def test_coordinator_does_not_republish_unchanged_data():
    # Without always_update=False the coordinator re-notified every entity each
    # scan interval, so ~20 entities wrote a state (and a recorder row) even
    # when the cloud payload had not changed at all.
    source = (COMPONENT / "coordinator.py").read_text(encoding="utf-8")

    assert "always_update=False" in source


def test_lock_services_accept_a_device_target():
    # A target picker in the UI only appears when services.yaml declares it, and
    # Home Assistant merges the selection into call.data as device_id, so the
    # schema has to accept that key or the call is rejected as extra data.
    services = "\n" + (COMPONENT / "services.yaml").read_text(encoding="utf-8")
    init = (COMPONENT / "__init__.py").read_text(encoding="utf-8")
    lock_services = (
        "get_dynamic_password",
        "get_digit_passwords",
        "add_digit_password",
        "update_digit_password",
    )

    for service in lock_services:
        block = services.split(f"\n{service}:", 1)[1].split("\n\n", 1)[0]
        assert "target:" in block, f"{service} has no target block"
        assert "integration: desmanlock" in block, f"{service} target is not limited to this integration"

    assert "target:" not in services.split("\ncleanup_snapshots:", 1)[1]
    assert 'vol.Optional("device_id")' in init
    assert init.count("**SERVICE_TARGET_FIELDS") == len(lock_services)
    assert "def _lock_id_from_device_ids(" in init
