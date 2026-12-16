"""Read-only state gates as binary sensors."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DaysideEntity

if TYPE_CHECKING:
    from . import DaysideConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaysideConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One sensor per exposed gate and subject."""
    coordinator = entry.runtime_data
    async_add_entities(
        DaysideGateSensor(coordinator, item)
        for item in coordinator.entities_for("binary_sensor")
    )


class DaysideGateSensor(DaysideEntity, BinarySensorEntity):
    """On while the gate is satisfied for its subject."""

    @property
    def _gate(self) -> dict[str, Any] | None:
        gate = (self.coordinator.data or {}).get(self._uid)
        return gate if isinstance(gate, dict) else None

    @property
    def available(self) -> bool:
        """The server marks a gate with no current evaluation unavailable."""
        gate = self._gate
        return super().available and gate is not None and gate.get("available") is True

    @property
    def is_on(self) -> bool | None:
        """Whether the gate is satisfied."""
        gate = self._gate
        return None if gate is None else gate.get("on") is True

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """gate_id, subject, and when available state, reasons, expires_at, revision."""
        gate = self._gate
        attributes = gate.get("attributes") if gate else None
        return dict(attributes) if isinstance(attributes, dict) else None
