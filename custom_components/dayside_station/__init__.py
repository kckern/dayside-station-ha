"""The Dayside Station integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DaysideClient
from .const import PLATFORMS
from .coordinator import DaysideCoordinator

type DaysideConfigEntry = ConfigEntry[DaysideCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: DaysideConfigEntry) -> bool:
    """Set up Dayside Station from a config entry."""
    client = DaysideClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN]
    )
    coordinator = DaysideCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    _remove_stale_entities(hass, entry, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_stream()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DaysideConfigEntry) -> bool:
    """Unload a config entry. The stream task is cancelled with it."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


@callback
def _remove_stale_entities(
    hass: HomeAssistant, entry: DaysideConfigEntry, coordinator: DaysideCoordinator
) -> None:
    """Drop registry entries the manifest no longer lists."""
    wanted = {
        (platform.value, f"{entry.entry_id}_{item['uniqueId']}")
        for platform in PLATFORMS
        for item in coordinator.entities_for(platform.value)
    }
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (entity.domain, entity.unique_id) not in wanted:
            registry.async_remove(entity.entity_id)
