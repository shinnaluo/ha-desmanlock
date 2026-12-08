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


def test_ble_lookup_never_scans_through_the_habluetooth_wrapper():
    # Inside Home Assistant bleak.BleakScanner is habluetooth's wrapper: its
    # find_device_by_filter is one sweep of the already-discovered devices that
    # ignores its timeout and can even return a non-connectable address.
    # "Scanning" through it was dead time disguised as a 20 second scan; the
    # lookup now asks the manager for connectable adverts only and waits a
    # bounded moment for a just-woken lock to appear.
    source = (COMPONENT / "bluetooth.py").read_text(encoding="utf-8")

    assert "async_find_desman_device" not in source
    assert "BleakScanner.find_device_by_filter" not in source
    assert "from bleak import BleakClient\n" in source
    assert "bluetooth.async_ble_device_from_address(hass, lock_mac, connectable=True)" in source
    assert "ADV_GRACE_SECONDS" in source
    assert "async def _async_locate_device(" in source


def test_bluetooth_preflight_runs_concurrently_with_the_scan():
    # The cloud preflight, the protocol config and the device lookup/scan
    # depend on nothing but their own inputs, so a press must not pay them one
    # after another: two cloud round trips used to finish before the scan even
    # started.
    source = (COMPONENT / "bluetooth.py").read_text(encoding="utf-8")

    assert "preflight, protocol_result, located = await asyncio.gather(" in source
    assert "self._api.async_phone_open_control_state(lock_id)," in source
    assert "self._async_protocol(lock_mac)," in source
    assert "if not await self._api.async_phone_open_control_state(lock_id):" not in source


def test_protocol_config_is_cached_until_the_firmware_changes():
    source = (COMPONENT / "bluetooth.py").read_text(encoding="utf-8")

    assert "self._protocol_cache = (cache_key, self._id2_cipher_state, protocol)" in source
    assert "if self._protocol_cache is not None and self._protocol_cache[0] == cache_key:" in source
    # A failed unlock may mean the app-side encryption setting changed; drop
    # the cache so the next attempt re-asks the cloud instead of retrying a
    # stale protocol forever.
    assert "self._protocol_cache = None" in source.split("async def _async_reset_connection")[0]


def test_notifications_are_subscribed_once_per_connection():
    # start_notify/stop_notify around every packet cost two GATT round trips
    # per step; an ID2 unlock runs six to eight steps.
    source = (COMPONENT / "bluetooth.py").read_text(encoding="utf-8")

    assert "async def _async_ensure_notify(" in source
    assert "await client.start_notify(NOTIFY_CHARACTERISTIC, self._handle_notification)" in source
    assert "await client.stop_notify(" not in source


def test_unlock_button_does_not_wait_for_the_cloud_poll():
    # async_request_refresh only returns once the whole seven-request poll is
    # done; waiting for it held the press open after the door was already open.
    source = (COMPONENT / "button.py").read_text(encoding="utf-8")

    assert "self.hass.async_create_task(self.coordinator.async_request_refresh())" in source
    assert "await self.coordinator.async_request_refresh()" not in source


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


def test_battery_curve_is_not_fetched_on_every_poll():
    # The curve is a history chart that moves on the order of hours while the
    # poll runs every few minutes; asking for it every time spent one of seven
    # requests on an answer that had not changed.
    assert const.BATTERY_CURVE_POLL_INTERVAL == 12

    source = (COMPONENT / "coordinator.py").read_text(encoding="utf-8")
    assert "battery_due = self._polls_since_battery_curve >= BATTERY_CURVE_POLL_INTERVAL" in source
    assert 'asyncio.sleep(0, result=previous_data.get("battery_curve") or {})' in source
    assert "self._polls_since_battery_curve += 1" in source
    # No cached curve yet (first poll, or the previous fetch failed): refetch
    # instead of leaving the battery sensors empty for a whole cycle.
    assert 'or not (\n            previous_data.get("battery_curve") or {}\n        )' in source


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


def test_early_cloud_commands_only_move_the_request_earlier():
    # The three cloud packets fetched before the BLE step that consumes them
    # only depend on data we already hold. Speculation must not change what is
    # written to the lock or when: the same packet, in the same order, plus a
    # fallback that requests it again if the early call failed.
    assert const.BLE_EARLY_CLOUD_COMMANDS is True

    source = (COMPONENT / "bluetooth.py").read_text(encoding="utf-8")
    for early_call in (
        "self._speculate(self._api.async_id2_enable_command(lock_mac, self._id2_cipher_state))",
        "self._speculate(self._api.async_open_door_secret(lock_id, lock_mac))",
        "self._speculate(self._api.async_id2_token_r1_command(lock_mac))",
    ):
        assert early_call in source, early_call
    for fallback in (
        "lambda: self._api.async_id2_enable_command(lock_mac, self._id2_cipher_state)",
        "lambda: self._api.async_open_door_secret(lock_id, lock_mac)",
        "lambda: self._api.async_id2_token_r1_command(lock_mac)",
    ):
        assert fallback in source, fallback

    # The switch must short-circuit before creating a task, so flipping it
    # restores the v0.6.10 ordering without touching anything else.
    assert "if not BLE_EARLY_CLOUD_COMMANDS:" in source
    assert "if not task.cancelled():" in source

    # Unused speculation is cancelled on teardown instead of left running.
    reset = source.split("async def _async_reset_connection", 1)[1].split("async def", 1)[0]
    assert "self._cancel_speculation()" in reset
    close = source.split("async def async_close", 1)[1].split("def _speculate", 1)[0]
    assert "self._cancel_speculation()" in close

    # The BLE write order is untouched: enable, then the 0x65/0x66 state
    # machine, then token, then the challenge, then the unlock command.
    assert 'await self._async_id2_exchange(client, enable, "enable")' in source
    assert (
        "await self._async_lock_open_id2(client, lock_mac)\n        await self._async_id2_authenticate(client, lock_mac, token_task)"
        in source
    )
    order = [
        "await self._async_id2_prepare(client, lock_mac, enable_task)",
        "challenge_command = _command_bytes(secret_data)",
        "challenge_reply = await self._async_write_and_wait(client, challenge_command)",
        "unlock_command = _command_bytes(command_data)",
        "unlock_reply = await self._async_write_and_wait(client, unlock_command)",
    ]
    offsets = [source.index(marker) for marker in order]
    assert offsets == sorted(offsets), "BLE write order changed"


def test_pillow_is_not_imported_at_module_level():
    # Pillow is only needed to rotate an alarm snapshot, but a module-level
    # import made every Home Assistant start pay for it (~10 MB, ~140 ms).
    # Home Assistant's own image platform does not import it either, so the
    # integration must not be the one that pulls it in.
    import ast

    source = (COMPONENT / "api.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Import):
            assert all(alias.name != "PIL" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "PIL"

    assert "_ROTATE_TRANSPOSE" in source
    assert "image_bytes = _rotate_snapshot(image_bytes, SNAPSHOT_ROTATE_CW)" in source
    # The import has to sit inside the helper, not in the class body either.
    helper = source.split("def _rotate_snapshot", 1)[1].split("@dataclass", 1)[0]
    assert "from PIL import Image" in helper


def test_debug_only_work_is_skipped_when_debug_logging_is_off():
    # sorted() over every key of every cloud response is decoration for a debug
    # line; building it unconditionally costs a sort on each of the thousands
    # of responses the poll produces over a year.
    source = (COMPONENT / "api.py").read_text(encoding="utf-8")
    assert "if _LOGGER.isEnabledFor(logging.DEBUG):" in source
    assert "sorted(result) if isinstance(result, dict) else None" in source
