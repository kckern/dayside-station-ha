"""Inbound triggers as buttons."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import AuthFailed, DaysideError, RateLimited
from .const import LOGGER
from .entity import DaysideEntity

if TYPE_CHECKING:
    from . import DaysideConfigEntry

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaysideConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One button per inbound trigger."""
    coordinator = entry.runtime_data
    async_add_entities(
        DaysideTriggerButton(coordinator, item)
        for item in coordinator.entities_for("button")
    )


class DaysideTriggerButton(DaysideEntity, ButtonEntity):
    """Pressing it fires the trigger in Dayside Station."""

    async def async_press(self) -> None:
        """Fire the trigger. A press inside the 2 s window is logged only."""
        try:
            await self.coordinator.client.fire_trigger(self._uid)
        except RateLimited as err:
            LOGGER.warning(
                "%s was pressed again too soon; Dayside Station accepts it in %s s",
                self.entity_id,
                err.retry_after,
            )
        except AuthFailed as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                "Dayside Station refused the token; pair again"
            ) from err
        except DaysideError as err:
            raise HomeAssistantError(
                f"Dayside Station refused the press: {err}"
            ) from err
