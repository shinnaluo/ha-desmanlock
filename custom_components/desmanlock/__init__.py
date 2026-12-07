"""Desman Lock integration."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from .api import DesmanLockApiClient
from .const import (
    CONF_LOCK_ID,
    CONF_PHONE,
    CONF_REGION_ID,
    CONF_UNLOCK_HOLD_SECONDS,
    DEFAULT_REGION_ID,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SNAPSHOT_RETENTION_DAYS,
    DEFAULT_UNLOCK_HOLD_SECONDS,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    PLATFORMS,
    SERVICE_ADD_DIGIT_PASSWORD,
    SERVICE_CLEANUP_SNAPSHOTS,
    SERVICE_GET_DIGIT_PASSWORDS,
    SERVICE_GET_DYNAMIC_PASSWORD,
    SERVICE_UPDATE_DIGIT_PASSWORD,
    SNAPSHOT_CLEANUP_INTERVAL_HOURS,
)
from .coordinator import DesmanLockDataUpdateCoordinator
from .snapshot_cleanup import async_purge_expired_snapshots

_LOGGER = logging.getLogger(__name__)

type DesmanLockConfigEntry = ConfigEntry[DesmanLockDataUpdateCoordinator]

SERVICE_LOCK_ID = vol.Optional(CONF_LOCK_ID)
# ``target: device:`` in services.yaml lands in ``call.data["device_id"]`` after
# Home Assistant merges the target into the service data. Accepting it here is
# what lets the UI offer a device picker instead of asking for the internal id.
SERVICE_DEVICE_ID = vol.Optional("device_id")
SERVICE_TARGET_FIELDS = {
    SERVICE_LOCK_ID: cv.string,
    SERVICE_DEVICE_ID: vol.Any(cv.string, [cv.string]),
}
SERVICE_NAMES = (
    SERVICE_GET_DYNAMIC_PASSWORD,
    SERVICE_GET_DIGIT_PASSWORDS,
    SERVICE_ADD_DIGIT_PASSWORD,
    SERVICE_UPDATE_DIGIT_PASSWORD,
    SERVICE_CLEANUP_SNAPSHOTS,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up global Desman Lock services."""
    _async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DesmanLockConfigEntry) -> bool:
    """Set up Desman Lock from a config entry."""
    _async_setup_services(hass)
    config = {**entry.data, **entry.options}
    configured_lock_id = config.get(CONF_LOCK_ID)
    if not configured_lock_id:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="missing_lock_id")
    lock_id = str(configured_lock_id)
    api = DesmanLockApiClient(
        phone=config[CONF_PHONE],
        password=config[CONF_PASSWORD],
        region_id=config.get(CONF_REGION_ID, DEFAULT_REGION_ID),
        hass=hass,
    )
    scan_interval = int(config.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    # Options written by an older version (or hand-edited storage) can carry a
    # value outside the range the options form allows. Clamp instead of letting
    # the coordinator poll once per second.
    clamped = min(MAX_SCAN_INTERVAL, max(MIN_SCAN_INTERVAL, scan_interval))
    if clamped != scan_interval:
        _LOGGER.warning(
            "Configured scan interval %ss is outside %s-%ss, using %ss",
            scan_interval,
            MIN_SCAN_INTERVAL,
            MAX_SCAN_INTERVAL,
            clamped,
        )
        scan_interval = clamped
    coordinator = DesmanLockDataUpdateCoordinator(
        hass,
        api,
        lock_id,
        scan_interval,
        int(config.get(CONF_UNLOCK_HOLD_SECONDS, DEFAULT_UNLOCK_HOLD_SECONDS)),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Purge alarm snapshots older than the retention window: once at startup
    # and every few hours afterwards. One shared schedule per HA instance,
    # regardless of how many lock entries are configured.
    cleanup_key = f"{DOMAIN}_snapshot_cleanup_unsub"

    async def _scheduled_cleanup(_now: Any) -> None:
        deleted, _kept = await async_purge_expired_snapshots(hass, DEFAULT_SNAPSHOT_RETENTION_DAYS)
        if deleted:
            _LOGGER.info("Removed %d expired alarm snapshot(s)", deleted)

    if cleanup_key not in hass.data:
        await _scheduled_cleanup(None)
        hass.data[cleanup_key] = async_track_time_interval(
            hass,
            _scheduled_cleanup,
            timedelta(hours=SNAPSHOT_CLEANUP_INTERVAL_HOURS),
        )

    return True


async def async_migrate_entry(hass: HomeAssistant, entry: DesmanLockConfigEntry) -> bool:
    """Migrate entity IDs and drop the obsolete lock entity."""
    version = entry.version
    if version > 3:
        return False

    if version == 1:
        registry = er.async_get(hass)
        unique_id_prefix = f"{DOMAIN}_{entry.data[CONF_LOCK_ID]}_"
        for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
            if registry_entry.platform != DOMAIN or not registry_entry.unique_id.startswith(unique_id_prefix):
                continue

            new_entity_id = f"{registry_entry.domain}.{slugify(registry_entry.unique_id)}"
            if registry_entry.entity_id == new_entity_id:
                continue
            if existing_entry := registry.async_get(new_entity_id):
                _LOGGER.error(
                    "Cannot migrate entity ID %s to %s because it is already used by %s",
                    registry_entry.entity_id,
                    new_entity_id,
                    existing_entry.unique_id,
                )
                return False
            registry.async_update_entity(registry_entry.entity_id, new_entity_id=new_entity_id)

        version = 2
        hass.config_entries.async_update_entry(entry, version=version)

    if version == 2:
        # The lock platform was replaced by an unlock button plus a lock-state
        # binary sensor. Remove the stale registry entry so it does not linger
        # as an unavailable entity in Home Assistant.
        registry = er.async_get(hass)
        obsolete_unique_id = f"{DOMAIN}_{entry.data[CONF_LOCK_ID]}_lock"
        for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                registry_entry.platform == DOMAIN
                and registry_entry.domain == "lock"
                and registry_entry.unique_id == obsolete_unique_id
            ):
                _LOGGER.info(
                    "Removing obsolete Desman lock entity %s (replaced by a button)",
                    registry_entry.entity_id,
                )
                registry.async_remove(registry_entry.entity_id)

        version = 3
        hass.config_entries.async_update_entry(entry, version=version)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: DesmanLockConfigEntry) -> bool:
    """Unload a Desman Lock config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        entry.runtime_data.cancel_unlock_hold()
        entry.runtime_data.cancel_log_hold()
        await entry.runtime_data.bluetooth.async_close()
        if not any(
            other.state is ConfigEntryState.LOADED
            for other in hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != entry.entry_id
        ):
            for service in SERVICE_NAMES:
                hass.services.async_remove(DOMAIN, service)
            cleanup_key = f"{DOMAIN}_snapshot_cleanup_unsub"
            if unsub := hass.data.pop(cleanup_key, None):
                unsub()
    return unloaded


def _async_setup_services(hass: HomeAssistant) -> None:
    """Register Desman Lock services."""
    if hass.services.has_service(DOMAIN, SERVICE_GET_DYNAMIC_PASSWORD):
        return

    async def get_dynamic_password(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator_from_call(hass, call)
        lock_id = _lock_id_from_call(coordinator, call)
        return {"data": await coordinator.api.async_dynamic_password(lock_id)}

    async def get_digit_passwords(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator_from_call(hass, call)
        lock_id = _lock_id_from_call(coordinator, call)
        return {"data": await coordinator.api.async_digit_passwords(lock_id)}

    async def add_digit_password(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator_from_call(hass, call)
        lock_id = _lock_id_from_call(coordinator, call)
        result = await coordinator.api.async_add_digit_password(
            lock_id,
            call.data["real_time_switch"],
            call.data["range_time"],
            call.data.get("remarks", ""),
            call.data.get("alarm_switch", 0),
        )
        return {"data": result}

    async def update_digit_password(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator_from_call(hass, call)
        result = await coordinator.api.async_update_digit_password(
            call.data["id"],
            call.data.get("remarks", ""),
            call.data["real_time_switch"],
            call.data["range_time"],
            call.data["state"],
        )
        return {"data": result}

    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_GET_DYNAMIC_PASSWORD,
        get_dynamic_password,
        schema=vol.Schema({**SERVICE_TARGET_FIELDS}),
        supports_response=SupportsResponse.ONLY,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_GET_DIGIT_PASSWORDS,
        get_digit_passwords,
        schema=vol.Schema({**SERVICE_TARGET_FIELDS}),
        supports_response=SupportsResponse.ONLY,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_ADD_DIGIT_PASSWORD,
        add_digit_password,
        schema=vol.Schema(
            {
                **SERVICE_TARGET_FIELDS,
                vol.Required("real_time_switch"): vol.In((0, 1)),
                vol.Required("range_time"): cv.string,
                vol.Optional("remarks", default=""): cv.string,
                vol.Optional("alarm_switch", default=0): vol.In((0, 1)),
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_UPDATE_DIGIT_PASSWORD,
        update_digit_password,
        schema=vol.Schema(
            {
                **SERVICE_TARGET_FIELDS,
                vol.Required("id"): cv.string,
                vol.Optional("remarks", default=""): cv.string,
                vol.Required("real_time_switch"): vol.In((0, 1)),
                vol.Required("range_time"): cv.string,
                vol.Required("state"): cv.positive_int,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )

    async def cleanup_snapshots(call: ServiceCall) -> dict[str, Any]:
        retention = int(call.data.get("retention_days", DEFAULT_SNAPSHOT_RETENTION_DAYS))
        deleted, kept = await async_purge_expired_snapshots(hass, retention)
        return {"deleted": deleted, "kept": kept, "retention_days": retention}

    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_CLEANUP_SNAPSHOTS,
        cleanup_snapshots,
        schema=vol.Schema(
            {
                vol.Optional("retention_days", default=DEFAULT_SNAPSHOT_RETENTION_DAYS): cv.positive_int,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )


def _coordinator_from_call(hass: HomeAssistant, call: ServiceCall) -> DesmanLockDataUpdateCoordinator:
    """Return the first coordinator, or one matching the requested lock."""
    entries = hass.config_entries.async_entries(DOMAIN)
    # ``target`` in services.yaml arrives as ``device_id``; ``lock_id`` stays as
    # the YAML-friendly alternative and still wins when both are given.
    requested_lock_id = call.data.get(CONF_LOCK_ID)
    if not requested_lock_id and (device_ids := _as_device_id_list(call.data.get("device_id"))):
        requested_lock_id = _lock_id_from_device_ids(hass, device_ids)
        if requested_lock_id is None:
            # A device was selected but it is not one of ours (wrong integration
            # in the target picker). Say so instead of silently using the only
            # configured lock.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="lock_not_loaded",
                translation_placeholders={"lock_id": ", ".join(device_ids)},
            )
    loaded_entries = [entry for entry in entries if entry.state is ConfigEntryState.LOADED]
    if not requested_lock_id and len(loaded_entries) > 1:
        available = ", ".join(str(entry.runtime_data.lock_id) for entry in loaded_entries)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="lock_id_required",
            translation_placeholders={"available": available},
        )
    for entry in loaded_entries:
        coordinator = entry.runtime_data
        if not requested_lock_id or str(coordinator.lock_id) == str(requested_lock_id):
            return coordinator
    # Distinguish "that lock is not loaded" from "no entry is loaded at all":
    # the first one is a wrong lock_id in the service call, the second one is a
    # setup problem, and the old single message sent users hunting for the
    # wrong cause.
    if requested_lock_id and loaded_entries:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="lock_not_loaded",
            translation_placeholders={"lock_id": str(requested_lock_id)},
        )
    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_loaded_entry")


def _as_device_id_list(value: Any) -> list[str]:
    """Normalize the ``device_id`` value Home Assistant puts in the call data.

    A single device target arrives as a string, a multiple selection as a list;
    the config entry selector used by older automations may hand over an empty
    string.
    """
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    return []


def _lock_id_from_device_ids(hass: HomeAssistant, device_ids: list[str]) -> str | None:
    """Map a ``target: device`` selection to the lock id of that device.

    The device entry is keyed by ``(DOMAIN, lock_id)``, so the identifier is the
    lock id the cloud uses. Unknown or foreign device ids are ignored and the
    caller reports a clear error instead of raising a KeyError from inside the
    device registry.
    """
    registry = dr.async_get(hass)
    for device_id in device_ids:
        if (device := registry.async_get(device_id)) is None:
            continue
        for domain, identifier in device.identifiers:
            if domain == DOMAIN:
                return str(identifier)
    return None


def _lock_id_from_call(coordinator: DesmanLockDataUpdateCoordinator, call: ServiceCall) -> str:
    """Return lock id from service call or coordinator."""
    return str(call.data.get(CONF_LOCK_ID) or coordinator.lock_id or coordinator.data.get("lock_id"))
