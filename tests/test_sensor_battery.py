"""Behavioural test for the merged small-battery sensor and its migration.

``sensor.py`` pulls in the coordinator, which imports the Bluetooth transport
and therefore ``homeassistant.components.bluetooth`` -> ``usb`` -> ``serial``.
None of that is part of this behaviour, so the coordinator module is stubbed
the same way ``test_ble_exchange.py`` stubs bleak.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import types

COMPONENT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "desmanlock"


def _load_sensor() -> types.ModuleType:
    coordinator = types.ModuleType("custom_components.desmanlock.coordinator")
    coordinator.DesmanLockDataUpdateCoordinator = type("DesmanLockDataUpdateCoordinator", (), {})
    sys.modules["custom_components.desmanlock.coordinator"] = coordinator

    spec = importlib.util.spec_from_file_location(
        "custom_components.desmanlock.sensor",
        COMPONENT / "sensor.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before exec_module: dataclasses resolves the module of a
    # frozen dataclass through sys.modules and fails on None otherwise.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    # Drop the coordinator stub again: test_wiring asserts that no test leaves
    # the real coordinator (and through it the Bluetooth stack) imported.
    del sys.modules["custom_components.desmanlock.coordinator"]
    return module


sensor = _load_sensor()


def _coordinator(detail: dict, curve: dict) -> object:
    """Return the two data keys the battery helpers read."""
    instance = type("Coordinator", (), {})()
    instance.data = {"detail": detail, "detail_config": {"lockDetailInfo": detail}, "battery_curve": curve}
    return instance


def test_the_same_cell_is_only_published_once():
    # 0.6.14 and earlier had "小电池电量" (from the curve) and "猫眼电量" (from
    # the detail payload) side by side, showing the same physical battery.
    battery_keys = sorted(
        description.key
        for description in sensor.SENSORS
        if description.device_class is not None and getattr(description.device_class, "value", "") == "battery"
    )
    assert battery_keys == ["battery_percentage", "small_battery_percentage"]


def test_the_current_value_wins_over_the_curve():
    coordinator = _coordinator(
        {"catBatteryPercentage": "88"},
        {"smallBatteryPercentList": [{"date": "2026-12-10", "percent": 77}]},
    )
    assert sensor._small_battery_percent(coordinator) == 88
    assert sensor._small_battery_reported(coordinator) is True


def test_the_curve_is_the_fallback_when_the_detail_payload_omits_it():
    coordinator = _coordinator(
        {},
        {"smallBatteryPercentList": [{"date": "2026-12-10", "percent": "77%"}]},
    )
    assert sensor._small_battery_percent(coordinator) == 77
    assert sensor._small_battery_reported(coordinator) is True


def test_the_older_field_name_still_resolves():
    coordinator = _coordinator({"cateyeBattery": 64}, {})
    assert sensor._small_battery_percent(coordinator) == 64


def test_a_lock_without_a_small_battery_gets_no_sensor():
    coordinator = _coordinator({"batteryPercentage": 90}, {})
    assert sensor._small_battery_reported(coordinator) is False
    assert sensor._small_battery_percent(coordinator) is None


def test_the_curve_is_published_as_attributes_in_date_order():
    coordinator = _coordinator(
        {"catBatteryPercentage": 88},
        {
            "smallBatteryPercentList": [
                {"date": "2026-12-10", "percent": 77},
                {"date": "2026-12-08", "percent": 80},
                {"date": "2026-12-09", "percent": None},
            ]
        },
    )
    attributes = sensor._small_battery_curve_attributes(coordinator)
    assert attributes["small_battery_curve_start"] == "2026-12-08"
    assert attributes["small_battery_curve_end"] == "2026-12-10"
    assert [point["percent"] for point in attributes["small_battery_curve"]] == [80, 77]


def test_no_curve_means_no_attributes():
    assert sensor._small_battery_curve_attributes(_coordinator({"catBatteryPercentage": 88}, {})) is None


class _FakeRegistry:
    """Minimal stand-in for the entity registry API used by the migration."""

    def __init__(self, entries: dict[str, str]) -> None:
        self.entries = dict(entries)  # unique_id -> entity_id
        self.renamed: list[tuple[str, str]] = []
        self.removed: list[str] = []

    def async_get_entity_id(self, _domain: str, _platform: str, unique_id: str) -> str | None:
        return self.entries.get(unique_id)

    def async_update_entity(self, entity_id: str, new_unique_id: str) -> None:
        self.renamed.append((entity_id, new_unique_id))
        old = next(key for key, value in self.entries.items() if value == entity_id)
        self.entries[new_unique_id] = self.entries.pop(old)

    def async_remove(self, entity_id: str) -> None:
        self.removed.append(entity_id)
        for key in [key for key, value in self.entries.items() if value == entity_id]:
            del self.entries[key]


def _run_migration(registry: _FakeRegistry) -> None:
    sensor.er.async_get = lambda _hass: registry
    sensor._migrate_merged_battery_entity(object(), "42")


def test_a_lone_peephole_entity_is_renamed_so_the_entity_id_survives():
    registry = _FakeRegistry({"desmanlock_42_cateye_battery_percentage": "sensor.door_cateye"})
    _run_migration(registry)
    assert registry.renamed == [("sensor.door_cateye", "desmanlock_42_small_battery_percentage")]
    assert registry.removed == []


def test_the_duplicate_is_removed_when_both_entities_exist():
    registry = _FakeRegistry(
        {
            "desmanlock_42_cateye_battery_percentage": "sensor.door_cateye",
            "desmanlock_42_small_battery_percentage": "sensor.door_small",
        }
    )
    _run_migration(registry)
    assert registry.removed == ["sensor.door_cateye"]
    assert registry.renamed == []


def test_an_unrelated_lock_is_untouched():
    registry = _FakeRegistry({"desmanlock_9_cateye_battery_percentage": "sensor.other_cateye"})
    _run_migration(registry)
    assert registry.removed == []
    assert registry.renamed == []
