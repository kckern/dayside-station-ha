"""Tests for the binary_sensor, button and event platforms."""

from __future__ import annotations

from datetime import timedelta
import json
import logging

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.dayside_station.api import ApiError, RateLimited, SseEvent

from .conftest import END, GATE_UID, TRIGGER_UID, gate_state, hello

SENSOR = "binary_sensor.dayside_station_learner_a_day_complete"
BUTTON = "button.dayside_station_story_time"
EVENT = "event.dayside_station_story_time"


def state_event(event_id: str, gate: dict) -> SseEvent:
    return SseEvent(
        event_id, "state", json.dumps({"type": "state", "entities": {GATE_UID: gate}})
    )


async def test_binary_sensor_follows_the_stream(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    state = hass.states.get(SENSOR)
    assert state.state == STATE_OFF
    assert state.attributes["gate_id"] == "school.day-complete"
    assert state.attributes["subject"] == "learner:learner-a"
    assert state.attributes["friendly_name"] == "Dayside Station Learner A day complete"

    await fake_client.push(hass, hello("e.0"), state_event("e.1", gate_state(True)))
    state = hass.states.get(SENSOR)
    assert state.state == STATE_ON
    assert state.attributes["state"] == "satisfied"

    # The server marks a gate with no current evaluation unavailable.
    await fake_client.push(hass, state_event("e.2", gate_state(False, available=False)))
    assert hass.states.get(SENSOR).state == STATE_UNAVAILABLE

    await fake_client.push(hass, state_event("e.3", gate_state(False)))
    assert hass.states.get(SENSOR).state == STATE_OFF


async def test_entities_unavailable_after_stream_grace_period(
    hass: HomeAssistant, setup_entry, fake_client, freezer
) -> None:
    await fake_client.push(hass, hello("e.0"), END)
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    for entity_id in (SENSOR, BUTTON, EVENT):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    await fake_client.push(hass, hello("e.0"))
    assert hass.states.get(SENSOR).state == STATE_OFF
    assert hass.states.get(BUTTON).state == STATE_UNKNOWN


async def test_button_press_fires_trigger(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": BUTTON}, blocking=True
    )
    fake_client.fire_trigger.assert_awaited_once_with(TRIGGER_UID)


async def test_button_rate_limited_is_logged_not_raised(
    hass: HomeAssistant, setup_entry, fake_client, caplog
) -> None:
    fake_client.fire_trigger.side_effect = RateLimited("slow", 2)
    with caplog.at_level(logging.WARNING):
        await hass.services.async_call(
            "button", "press", {"entity_id": BUTTON}, blocking=True
        )
    assert "pressed again too soon" in caplog.text


async def test_button_other_error_is_raised(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    fake_client.fire_trigger.side_effect = ApiError(404, "TRIGGER_NOT_EXPOSED", "no")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {"entity_id": BUTTON}, blocking=True
        )


async def test_event_entity_fires_on_trigger(
    hass: HomeAssistant, setup_entry, fake_client
) -> None:
    assert hass.states.get(EVENT).state == STATE_UNKNOWN
    assert hass.states.get(EVENT).attributes["event_types"] == ["fired"]
    await fake_client.push(
        hass,
        hello("e.0"),
        SseEvent(
            "e.1",
            "trigger",
            json.dumps(
                {
                    "type": "trigger",
                    "uniqueId": TRIGGER_UID,
                    "data": {
                        "location": "den",
                        "type": "nfc",
                        "value": "04a1b2c3",
                        "action": "play",
                        "target": "den-tv",
                    },
                }
            ),
        ),
    )
    state = hass.states.get(EVENT)
    assert state.state != STATE_UNKNOWN
    assert state.attributes["event_type"] == "fired"
    assert state.attributes["location"] == "den"
    assert state.attributes["value"] == "04a1b2c3"
    assert state.attributes["action"] == "play"
    assert state.attributes["target"] == "den-tv"
