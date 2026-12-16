"""Tests for entry setup and unload."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.dayside_station.api import AuthFailed, CannotConnect
from custom_components.dayside_station.const import DOMAIN

from .conftest import GATE_UID, TRIGGER_UID

CLIENT = "custom_components.dayside_station.DaysideClient"


async def test_setup_creates_one_device_with_entities(
    hass: HomeAssistant, setup_entry
) -> None:
    devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), setup_entry.entry_id
    )
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, setup_entry.entry_id)}
    assert devices[0].name == "Dayside Station"
    assert devices[0].configuration_url.endswith(
        "/admin/system/integrations/homeassistant/bridge"
    )

    entities = er.async_entries_for_config_entry(
        er.async_get(hass), setup_entry.entry_id
    )
    assert {(e.domain, e.unique_id, e.entity_id) for e in entities} == {
        (
            "binary_sensor",
            f"{setup_entry.entry_id}_{GATE_UID}",
            "binary_sensor.dayside_station_learner_a_day_complete",
        ),
        (
            "button",
            f"{setup_entry.entry_id}_{TRIGGER_UID}",
            "button.dayside_station_story_time",
        ),
        (
            "event",
            f"{setup_entry.entry_id}_{TRIGGER_UID}",
            "event.dayside_station_story_time",
        ),
    }
    assert all(e.device_id == devices[0].id for e in entities)


async def test_reload_with_smaller_manifest_removes_entities(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    fake_client.manifest_data["entities"] = fake_client.manifest_data["entities"][:1]
    assert await hass.config_entries.async_reload(setup_entry.entry_id)
    await hass.async_block_till_done()
    entities = er.async_entries_for_config_entry(
        er.async_get(hass), setup_entry.entry_id
    )
    assert [e.domain for e in entities] == ["binary_sensor"]
    assert hass.states.get("button.dayside_station_story_time") is None


async def test_unload(hass: HomeAssistant, setup_entry) -> None:
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert setup_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retries_when_unreachable(
    hass: HomeAssistant, config_entry, fake_client
) -> None:
    fake_client.manifest.side_effect = CannotConnect("down")
    config_entry.add_to_hass(hass)
    with patch(CLIENT, return_value=fake_client):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_with_refused_token_starts_reauth(
    hass: HomeAssistant, config_entry, fake_client
) -> None:
    fake_client.manifest.side_effect = AuthFailed("revoked")
    config_entry.add_to_hass(hass)
    with patch(CLIENT, return_value=fake_client):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]
