"""Event platform for Desman Lock.

Every newly observed unlock is published as an event entity so an automation can
use the visual editor (``trigger: event.received``) instead of watching a sensor
state change. The bus event :data:`~.const.EVENT_UNLOCK` carries the same data
for YAML automations.
"""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import EVENT_UNLOCK, UNLOCK_EVENT_TYPE
from .coordinator import DesmanLockDataUpdateCoordinator
from .entity import DesmanLockEntity, entity_identity, entity_unique_id

# Keys copied from the bus event into the entity attributes. ``lock_id`` and
# ``lock_name`` are left out: they identify the entity itself.
_EVENT_ATTRIBUTE_KEYS = ("person", "finger", "hand", "method", "date", "time", "datetime", "content")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the unlock event entity."""
    coordinator: DesmanLockDataUpdateCoordinator = entry.runtime_data
    async_add_entities([DesmanLockUnlockEvent(coordinator)])


class DesmanLockUnlockEvent(DesmanLockEntity, EventEntity):
    """An event entity that fires once per opening.

    The coordinator owns the "is this a new record" logic, so this entity only
    mirrors the bus event. That keeps a single de-duplication rule for both the
    entity and YAML automations.
    """

    _attr_event_types = [UNLOCK_EVENT_TYPE]
    _attr_icon = "mdi:lock-open-variant"
    _attr_translation_key = "unlock"

    def __init__(self, coordinator: DesmanLockDataUpdateCoordinator) -> None:
        """Initialize the event entity."""
        super().__init__(coordinator)
        identity = entity_identity(self.lock_id, "unlock")
        self.entity_id = f"event.{identity}"
        self._attr_unique_id = entity_unique_id(self.lock_id, "unlock")

    async def async_added_to_hass(self) -> None:
        """Subscribe to the unlock bus event."""
        await super().async_added_to_hass()
        self.async_on_remove(self.hass.bus.async_listen(EVENT_UNLOCK, self._handle_unlock))

    @callback
    def _handle_unlock(self, event: Event) -> None:
        """Fire the entity event when this lock reports a new unlock."""
        if str(event.data.get("lock_id")) != self.lock_id:
            return
        self._trigger_event(UNLOCK_EVENT_TYPE, {key: event.data.get(key) for key in _EVENT_ATTRIBUTE_KEYS})
        # ``EventEntity._trigger_event`` only stores the payload; the state is
        # written here so the entity fires immediately instead of waiting for
        # the next coordinator refresh.
        self.async_write_ha_state()
