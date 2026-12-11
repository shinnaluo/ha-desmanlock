"""Sensor platform for Desman Lock."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import DesmanLockDataUpdateCoordinator
from .entity import DesmanLockEntity, entity_identity, entity_unique_id
from .helpers import extract_open_user, latest_open_time_record, latest_open_user_record


# Fields the cloud uses for the small (peephole camera) battery. The newer
# payload calls it "catBatteryPercentage", older ones "cateyeBattery".
_SMALL_BATTERY_KEYS = ("catBatteryPercentage", "cateyeBattery")


@dataclass(frozen=True, kw_only=True)
class DesmanSensorEntityDescription(SensorEntityDescription):
    """Desman Lock sensor description."""

    value_fn: Callable[[DesmanLockDataUpdateCoordinator], Any]
    attributes_fn: Callable[[DesmanLockDataUpdateCoordinator], dict[str, Any]] | None = None
    exists_fn: Callable[[DesmanLockDataUpdateCoordinator], bool] | None = None


SENSORS: tuple[DesmanSensorEntityDescription, ...] = (
    DesmanSensorEntityDescription(
        key="battery_percentage",
        translation_key="battery_percentage",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        value_fn=lambda coordinator: _as_percent(
            _first_value(
                _detail_and_config(coordinator),
                coordinator.data.get("detail", {}),
                coordinator.data.get("lock", {}),
                "batteryPercentage",
                "batteryLevel",
            )
        ),
    ),
    # One sensor for one battery. The cloud reports the same cell twice: as a
    # current value in the detail payload ("catBatteryPercentage", named after
    # the peephole camera) and as a daily history curve
    # ("smallBatteryPercentList"). Those two used to be two sensors, so a
    # dashboard showed the same battery twice, usually with one of them stuck
    # at "unknown" depending on which field the firmware fills in. The current
    # value wins, the curve is the fallback and is published as attributes.
    DesmanSensorEntityDescription(
        key="small_battery_percentage",
        translation_key="small_battery_percentage",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        value_fn=lambda coordinator: _small_battery_percent(coordinator),
        attributes_fn=lambda coordinator: _small_battery_curve_attributes(coordinator),
        exists_fn=lambda coordinator: _small_battery_reported(coordinator),
    ),
    DesmanSensorEntityDescription(
        key="battery_status",
        translation_key="battery_status",
        value_fn=lambda coordinator: _first_value(
            _detail_and_config(coordinator), coordinator.data.get("detail", {}), "batteryStatus"
        ),
        exists_fn=lambda coordinator: _has_any_value(
            _detail_and_config(coordinator),
            coordinator.data.get("detail", {}),
            keys=("batteryStatus",),
        ),
    ),
    DesmanSensorEntityDescription(
        key="last_open_user",
        translation_key="last_open_user",
        value_fn=lambda coordinator: _last_open_user_state(coordinator),
        attributes_fn=lambda coordinator: _last_open_user_record_attributes(coordinator),
    ),
    DesmanSensorEntityDescription(
        key="last_open_mode",
        translation_key="last_open_mode",
        value_fn=lambda coordinator: (coordinator.data.get("last_open", {}) or {}).get("logType"),
        attributes_fn=lambda coordinator: _last_open_record_attributes(coordinator),
    ),
    DesmanSensorEntityDescription(
        key="last_open_time",
        translation_key="last_open_time",
        value_fn=lambda coordinator: _last_open_time_state(coordinator),
    ),
    DesmanSensorEntityDescription(
        key="open_door_log",
        translation_key="open_door_log",
        icon="mdi:bell",
        value_fn=lambda coordinator: _open_door_log_state(coordinator),
        attributes_fn=lambda coordinator: _open_door_log_attributes(coordinator),
    ),
    DesmanSensorEntityDescription(
        key="alarm_log",
        translation_key="alarm_log",
        icon="mdi:alert",
        value_fn=lambda coordinator: _alarm_log_state(coordinator),
        attributes_fn=lambda coordinator: _alarm_log_attributes(coordinator),
    ),
    DesmanSensorEntityDescription(
        key="action_log",
        translation_key="action_log",
        icon="mdi:history",
        value_fn=lambda coordinator: _action_log_state(coordinator),
        attributes_fn=lambda coordinator: _action_log_attributes(coordinator),
    ),
    DesmanSensorEntityDescription(
        key="network_signal",
        translation_key="network_signal",
        value_fn=lambda coordinator: _first_value(
            _detail_and_config(coordinator), coordinator.data.get("detail", {}), "networkSignal"
        ),
        exists_fn=lambda coordinator: _has_any_value(
            _detail_and_config(coordinator),
            coordinator.data.get("detail", {}),
            keys=("networkSignal",),
        ),
    ),
    DesmanSensorEntityDescription(
        key="wifi_ssid",
        translation_key="wifi_ssid",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("lockWifiSsid"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("lockWifiSsid",)),
    ),
    DesmanSensorEntityDescription(
        key="wifi_state",
        translation_key="wifi_state",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("lockWifiState"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("lockWifiState",)),
    ),
    DesmanSensorEntityDescription(
        key="network_mode",
        translation_key="network_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("networkMode"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("networkMode",)),
    ),
    DesmanSensorEntityDescription(
        key="software_version",
        translation_key="software_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("softwareVersion"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("softwareVersion",)),
    ),
    DesmanSensorEntityDescription(
        key="fingerprint_used_count",
        translation_key="fingerprint_used_count",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("fingerUsedNum"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("fingerUsedNum",)),
    ),
    DesmanSensorEntityDescription(
        key="fingerprint_available_count",
        translation_key="fingerprint_available_count",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("fingerUnusedNum"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("fingerUnusedNum",)),
    ),
    DesmanSensorEntityDescription(
        key="face_used_count",
        translation_key="face_used_count",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("faceUsedNum"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("faceUsedNum",)),
    ),
    DesmanSensorEntityDescription(
        key="face_available_count",
        translation_key="face_available_count",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("faceUnusedNum"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("faceUnusedNum",)),
    ),
    DesmanSensorEntityDescription(
        key="doorbell_volume",
        translation_key="doorbell_volume",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: _detail_and_config(coordinator).get("doorBellVolume"),
        exists_fn=lambda coordinator: _has_any_value(_detail_and_config(coordinator), keys=("doorBellVolume",)),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Desman Lock sensors."""
    coordinator: DesmanLockDataUpdateCoordinator = entry.runtime_data
    _migrate_merged_battery_entity(hass, str(coordinator.lock_id))
    added_keys: set[str] = set()

    def add_available_sensors() -> None:
        """Add sensors when a later refresh confirms their capability."""
        descriptions = [
            description
            for description in SENSORS
            if description.key not in added_keys
            and (description.exists_fn is None or description.exists_fn(coordinator))
        ]
        if not descriptions:
            return
        added_keys.update(description.key for description in descriptions)
        async_add_entities(DesmanLockSensor(coordinator, description) for description in descriptions)

    add_available_sensors()
    entry.async_on_unload(coordinator.async_add_listener(add_available_sensors))


class DesmanLockSensor(DesmanLockEntity, SensorEntity):
    """Desman Lock sensor."""

    entity_description: DesmanSensorEntityDescription

    def __init__(
        self,
        coordinator: DesmanLockDataUpdateCoordinator,
        description: DesmanSensorEntityDescription,
    ) -> None:
        """Initialize sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        identity = entity_identity(self.lock_id, description.key)
        self.entity_id = f"sensor.{identity}"
        self._attr_unique_id = entity_unique_id(self.lock_id, description.key)

    @property
    def native_value(self) -> Any:
        """Return native value."""
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return sensor-specific state attributes."""
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.coordinator)


def _first_value(*sources_and_keys: Any) -> Any:
    """Return the first non-empty value for keys across dictionaries."""
    sources = [item for item in sources_and_keys if isinstance(item, dict)]
    keys = [item for item in sources_and_keys if isinstance(item, str)]
    for key in keys:
        for source in sources:
            value = source.get(key)
            if value not in (None, ""):
                return value
    return None


def _detail_and_config(coordinator: DesmanLockDataUpdateCoordinator) -> dict[str, Any]:
    """Return the lock detail object from the detail-and-config response."""
    data = coordinator.data.get("detail_config") or {}
    return data.get("lockDetailInfo") or data.get("lockDetail") or data


def _as_percent(value: Any) -> float | int | None:
    """Coerce a cloud battery value to a number.

    Several app payloads return percentages as strings ("87"), and a battery
    sensor must publish a number, otherwise long-term statistics reject it.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return value
    try:
        return float(str(value).strip().rstrip("%"))
    except ValueError:
        return None


def _battery_curve_percentage(coordinator: DesmanLockDataUpdateCoordinator, battery_type: str) -> Any:
    """Return the latest percentage from the app's battery curve response."""
    curve = coordinator.data.get("battery_curve") or {}
    list_key = f"{battery_type}BatteryPercentList"
    records = curve.get(list_key)
    if not isinstance(records, list):
        return None
    valid_records = [
        record for record in records if isinstance(record, dict) and record.get("percent") not in (None, "")
    ]
    if not valid_records:
        return None
    latest = max(valid_records, key=lambda record: str(record.get("date") or ""))
    return latest.get("percent")


def _battery_curve_has_data(coordinator: DesmanLockDataUpdateCoordinator, battery_type: str) -> bool:
    """Return whether this battery curve was reported by the lock."""
    curve = coordinator.data.get("battery_curve") or {}
    return isinstance(curve.get(f"{battery_type}BatteryPercentList"), list)


def _small_battery_percent(coordinator: DesmanLockDataUpdateCoordinator) -> float | int | None:
    """Return the small battery level from the current value, else the curve."""
    current = _as_percent(
        _first_value(
            _detail_and_config(coordinator),
            coordinator.data.get("detail", {}),
            *_SMALL_BATTERY_KEYS,
        )
    )
    if current is not None:
        return current
    return _as_percent(_battery_curve_percentage(coordinator, "small"))


def _small_battery_reported(coordinator: DesmanLockDataUpdateCoordinator) -> bool:
    """Return whether the lock reports a small battery at all."""
    if _has_any_value(
        _detail_and_config(coordinator),
        coordinator.data.get("detail", {}),
        keys=_SMALL_BATTERY_KEYS,
    ):
        return True
    return _battery_curve_has_data(coordinator, "small")


def _small_battery_curve_attributes(coordinator: DesmanLockDataUpdateCoordinator) -> dict[str, Any] | None:
    """Return the small battery history as attributes of the battery sensor."""
    curve = coordinator.data.get("battery_curve") or {}
    records = curve.get("smallBatteryPercentList")
    if not isinstance(records, list):
        return None
    points = [
        {"date": record.get("date"), "percent": _as_percent(record.get("percent"))}
        for record in records
        if isinstance(record, dict) and record.get("percent") not in (None, "")
    ]
    if not points:
        return None
    points.sort(key=lambda point: str(point.get("date") or ""))
    return {
        "small_battery_curve": points,
        "small_battery_curve_start": points[0]["date"],
        "small_battery_curve_end": points[-1]["date"],
    }


def _migrate_merged_battery_entity(hass: HomeAssistant, lock_id: str) -> None:
    """Fold the removed peephole battery entity into the surviving one.

    Up to 0.6.14 the same cell appeared as both "小电池电量" and "猫眼电量".
    Both unique IDs may already be in the entity registry, so merely dropping
    the description would leave a permanently unavailable entity behind.
    Renaming keeps the entity ID, name override and history of the row the
    user actually has; when both rows exist the duplicate is removed.
    """
    if not lock_id:
        return
    registry = er.async_get(hass)
    legacy_unique_id = entity_unique_id(lock_id, "cateye_battery_percentage")
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, legacy_unique_id)
    if entity_id is None:
        return
    surviving_unique_id = entity_unique_id(lock_id, "small_battery_percentage")
    if registry.async_get_entity_id("sensor", DOMAIN, surviving_unique_id) is None:
        registry.async_update_entity(entity_id, new_unique_id=surviving_unique_id)
        return
    registry.async_remove(entity_id)


def _has_any_value(*sources: Any, keys: tuple[str, ...]) -> bool:
    """Return whether any source contains a non-empty capability field."""
    return any(
        isinstance(source, dict) and any(source.get(key) not in (None, "") for key in keys) for source in sources
    )


def _open_door_log_state(coordinator: DesmanLockDataUpdateCoordinator) -> str | None:
    """Return a concise state for the latest open-door log."""
    return _log_record_state(coordinator, "last_open")


def _open_door_log_attributes(coordinator: DesmanLockDataUpdateCoordinator) -> dict[str, Any]:
    """Return useful fields from the latest open-door log."""
    return _log_record_attributes(coordinator, "last_open", include_user=True)


def _last_open_user_state(coordinator: DesmanLockDataUpdateCoordinator) -> str | None:
    """Return the latest opener by scanning open-door records newest-first."""
    return latest_open_user_record(coordinator.data.get("records")).get("user")


def _last_open_user_record_attributes(
    coordinator: DesmanLockDataUpdateCoordinator,
) -> dict[str, Any]:
    """Return log time from the open-door record that provided the latest user."""
    record = latest_open_user_record(coordinator.data.get("records"))
    return {"logtime": record.get("datetime")}


def _last_open_time_state(coordinator: DesmanLockDataUpdateCoordinator) -> str | None:
    """Return the latest open-door time, excluding doorbell rings."""
    return latest_open_time_record(coordinator.data.get("records")).get("datetime")


def _last_open_record_attributes(
    coordinator: DesmanLockDataUpdateCoordinator,
) -> dict[str, Any]:
    """Return log time from the latest open-door record."""
    record = coordinator.data.get("last_open") or {}
    return {"logtime": record.get("datetime")}


def _alarm_log_state(coordinator: DesmanLockDataUpdateCoordinator) -> str | None:
    """Return a concise state for the latest alarm log."""
    return _log_record_state(coordinator, "last_alarm")


def _alarm_log_attributes(
    coordinator: DesmanLockDataUpdateCoordinator,
) -> dict[str, Any]:
    """Return useful fields from the latest alarm log."""
    return _log_record_attributes(coordinator, "last_alarm")


def _action_log_state(coordinator: DesmanLockDataUpdateCoordinator) -> str | None:
    """Return a concise state for the latest action log."""
    return _log_record_state(coordinator, "last_action")


def _action_log_attributes(
    coordinator: DesmanLockDataUpdateCoordinator,
) -> dict[str, Any]:
    """Return useful fields from the latest action log."""
    return _log_record_attributes(coordinator, "last_action")


def _log_record_state(
    coordinator: DesmanLockDataUpdateCoordinator,
    key: str,
) -> str | None:
    """Return a concise state for a latest log record."""
    record = coordinator.data.get(key) or {}
    return record.get("content") or record.get("logType")


def _log_record_attributes(
    coordinator: DesmanLockDataUpdateCoordinator,
    key: str,
    *,
    include_user: bool = False,
) -> dict[str, Any]:
    """Return common useful fields from a latest log record."""
    record = coordinator.data.get(key) or {}
    attributes = {
        "content": record.get("content"),
        "log_type": record.get("logType"),
        "log_type_int": record.get("logTypeInt"),
        "log_event_type": record.get("logEventType"),
        "time": record.get("datetime"),
        "picture": record.get("pic"),
        "video": record.get("video"),
    }
    if include_user:
        attributes["user"] = extract_open_user(record.get("content"))
    return attributes
