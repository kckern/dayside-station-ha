"""Tests for the coordinator and its stream loop."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.dayside_station.api import AuthFailed, CannotConnect, SseEvent
from custom_components.dayside_station.const import DOMAIN, EVENT_TRIGGER

from .conftest import END, GATE_UID, TRIGGER_UID, gate_state, hello


def state_event(event_id: str, on: bool) -> SseEvent:
    return SseEvent(
        event_id,
        "state",
        json.dumps({"type": "state", "entities": {GATE_UID: gate_state(on)}}),
    )


def trigger_event(event_id: str) -> SseEvent:
    data = {
        "location": "den",
        "type": "nfc",
        "value": "04:A1:B2:C3",
        "action": "play",
        "target": None,
    }
    return SseEvent(
        event_id,
        "trigger",
        json.dumps({"type": "trigger", "uniqueId": TRIGGER_UID, "data": data}),
    )


async def test_first_refresh_reads_manifest_and_state(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    coordinator = setup_entry.runtime_data
    assert setup_entry.state is ConfigEntryState.LOADED
    assert coordinator.manifest["entities"][0]["uniqueId"] == GATE_UID
    assert coordinator.data == {GATE_UID: gate_state(False)}
    # Setup did not wait for the stream, which is open and idle.
    assert fake_client.stream_calls == [None]
    assert coordinator.update_interval is None


async def test_hello_on_first_connect_rereads_state(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    coordinator = setup_entry.runtime_data
    fake_client.state_data["entities"][GATE_UID] = gate_state(True)
    await fake_client.push(hass, hello("e.0"))
    assert fake_client.state.await_count == 2
    assert coordinator.data[GATE_UID]["on"] is True
    assert coordinator.last_event_id == "e.0"
    assert coordinator.stream_connected


async def test_state_message_merges(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    coordinator = setup_entry.runtime_data
    await fake_client.push(hass, hello("e.0"))
    coordinator.data["other"] = {"on": True, "available": True, "attributes": {}}
    await fake_client.push(hass, state_event("e.1", True))
    assert coordinator.data[GATE_UID] == gate_state(True)
    assert "other" in coordinator.data
    assert coordinator.last_event_id == "e.1"


async def test_trigger_fires_bus_event_and_listener(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    coordinator = setup_entry.runtime_data
    events = async_capture_events(hass, EVENT_TRIGGER)
    heard: list[dict] = []
    remove = coordinator.async_add_trigger_listener(TRIGGER_UID, heard.append)
    await fake_client.push(hass, hello("e.0"), trigger_event("e.1"))
    payload = {
        "location": "den",
        "type": "nfc",
        "value": "04:A1:B2:C3",
        "action": "play",
        "target": None,
    }
    assert len(events) == 1
    assert events[0].data == {
        "entry_id": setup_entry.entry_id,
        "unique_id": TRIGGER_UID,
        "name": "Story time",
        **payload,
    }
    assert heard == [payload]
    remove()
    await fake_client.push(hass, trigger_event("e.2"))
    assert len(heard) == 1
    assert len(events) == 2


async def test_reconnects_with_backoff_and_last_event_id(
    hass: HomeAssistant, setup_entry, fake_client, backoff_delays
) -> None:
    await fake_client.push(hass, hello("e.0"), state_event("e.1", True), END)
    await fake_client.push(hass, CannotConnect("refused"))
    await fake_client.push(hass, END)
    assert fake_client.stream_calls == [None, "e.1", "e.1", "e.1"]
    assert backoff_delays == [1.0, 2.0, 4.0]
    # A hello resets the backoff.
    await fake_client.push(hass, hello("e.1"), END)
    assert backoff_delays == [1.0, 2.0, 4.0, 1.0]
    assert fake_client.stream_calls[-1] == "e.1"


async def test_backoff_caps_at_sixty_seconds(
    hass: HomeAssistant, setup_entry, fake_client, backoff_delays
) -> None:
    for _ in range(8):
        await fake_client.push(hass, END)
    assert backoff_delays == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]


async def test_unavailable_after_grace_period(
    hass: HomeAssistant, setup_entry, fake_client, freezer
) -> None:
    coordinator = setup_entry.runtime_data
    await fake_client.push(hass, hello("e.0"), END)
    assert not coordinator.stream_connected
    assert coordinator.stream_available

    freezer.tick(timedelta(seconds=29))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert coordinator.stream_available

    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert not coordinator.stream_available

    await fake_client.push(hass, hello("e.0"))
    assert coordinator.stream_available


async def test_reconnect_inside_grace_period_stays_available(
    hass: HomeAssistant, setup_entry, fake_client, freezer
) -> None:
    coordinator = setup_entry.runtime_data
    await fake_client.push(hass, hello("e.0"), END)
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass, dt_util.utcnow())
    await fake_client.push(hass, hello("e.0"))
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert coordinator.stream_available


async def test_manifest_changed_reloads_entry(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    first = setup_entry.runtime_data
    fake_client.manifest_data["entities"] = fake_client.manifest_data["entities"][:1]
    await fake_client.push(
        hass,
        hello("e.0"),
        SseEvent("e.1", "manifest_changed", '{"type": "manifest_changed"}'),
    )
    await hass.async_block_till_done()
    assert setup_entry.state is ConfigEntryState.LOADED
    assert setup_entry.runtime_data is not first
    assert fake_client.manifest.await_count == 2
    assert (
        setup_entry.runtime_data.manifest["entities"]
        == fake_client.manifest_data["entities"]
    )


async def test_resync_rereads_state(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    coordinator = setup_entry.runtime_data
    await fake_client.push(hass, hello("e.0"))
    fake_client.state_data["entities"][GATE_UID] = gate_state(True)
    await fake_client.push(hass, SseEvent("e.0", "resync", "{}"))
    assert setup_entry.runtime_data is coordinator
    assert coordinator.data[GATE_UID]["on"] is True
    assert fake_client.manifest.await_count == 2


async def test_resync_with_changed_manifest_reloads(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    first = setup_entry.runtime_data
    await fake_client.push(hass, hello("e.0"))
    fake_client.manifest_data["entities"][0]["name"] = "Renamed"
    await fake_client.push(hass, SseEvent("e.0", "resync", "{}"))
    await hass.async_block_till_done()
    assert setup_entry.runtime_data is not first
    assert setup_entry.state is ConfigEntryState.LOADED


async def test_unreadable_and_unknown_messages_are_ignored(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    coordinator = setup_entry.runtime_data
    await fake_client.push(
        hass,
        hello("e.0"),
        SseEvent("e.1", "state", "not json"),
        SseEvent("e.2", "something_new", "{}"),
    )
    assert coordinator.data == {GATE_UID: gate_state(False)}
    assert coordinator.last_event_id == "e.2"
    assert coordinator.stream_connected


async def test_unload_cancels_the_stream(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    await fake_client.push(hass, hello("e.0"))
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert setup_entry.state is ConfigEntryState.NOT_LOADED
    fake_client.queue.put_nowait(hello("e.9"))
    await asyncio.sleep(0)
    assert fake_client.queue.qsize() == 1
    assert fake_client.stream_calls == [None]


async def test_refused_token_on_stream_starts_reauth(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    await fake_client.push(hass, hello("e.0"), AuthFailed("revoked"))
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]
    assert flows[0]["context"]["entry_id"] == setup_entry.entry_id
    # The loop stops: no reconnect with a token the server refuses.
    assert fake_client.stream_calls == [None]
