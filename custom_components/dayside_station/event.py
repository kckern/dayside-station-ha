"""Outbound triggers as event entities."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import EVENT_TYPE_FIRED
from .entity import DaysideEntity

if TYPE_CHECKING:
    from . import DaysideConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaysideConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One event entity per outbound trigger."""
    coordinator = entry.runtime_data
    async_add_entities(
        DaysideTriggerEvent(coordinator, item)
        for item in coordinator.entities_for("event")
    )


class DaysideTriggerEvent(DaysideEntity, EventEntity):
    """Fires each time the trigger fires in Dayside Station."""

    _attr_event_types = [EVENT_TYPE_FIRED]

    async def async_added_to_hass(self) -> None:
        """Listen for this trigger on the stream."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_trigger_listener(self._uid, self._fired)
        )

    @callback
    def _fired(self, data: dict[str, Any]) -> None:
        self._trigger_event(EVENT_TYPE_FIRED, data)
        self.async_write_ha_state()
