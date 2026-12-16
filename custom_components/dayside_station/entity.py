"""Base entity for Dayside Station."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import DaysideCoordinator


class DaysideEntity(CoordinatorEntity[DaysideCoordinator]):
    """One manifest entry of one Dayside Station."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DaysideCoordinator, item: dict[str, Any]) -> None:
        """Key the entity on the server's unique id, scoped to the entry."""
        super().__init__(coordinator)
        self._uid: str = item["uniqueId"]
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{self._uid}"
        self._attr_name = item.get("name") or self._uid
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        """Unavailable once the stream has been down past the grace period."""
        return super().available and self.coordinator.stream_available
