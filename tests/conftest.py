"""Shared fixtures: a fake Dayside Station client and a set-up entry."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import copy
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dayside_station.api import SseEvent
from custom_components.dayside_station.const import CONF_PAIRING_ID, DOMAIN

URL = "http://dayside.test:3111"
TOKEN = "token-1"
PAIRING_ID = "pairing-1"

GATE_UID = "gate__school.day-complete__learner__learner-a"
TRIGGER_UID = "trigger__den__nfc__04a1b2c3"

MANIFEST: dict[str, Any] = {
    "device": {"name": "Dayside Station", "identifiers": ["household-a"]},
    "entities": [
        {
            "platform": "binary_sensor",
            "uniqueId": GATE_UID,
            "name": "Learner A day complete",
            "gateId": "school.day-complete",
            "subject": {"kind": "learner", "id": "learner-a"},
        },
        {
            "platform": "button",
            "uniqueId": TRIGGER_UID,
            "name": "Story time",
            "location": "den",
            "type": "nfc",
            "value": "04a1b2c3",
        },
        {
            "platform": "event",
            "uniqueId": TRIGGER_UID,
            "name": "Story time",
            "location": "den",
            "type": "nfc",
            "value": "04a1b2c3",
        },
    ],
    "skipped": [],
}


def gate_state(on: bool, available: bool = True) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "gate_id": "school.day-complete",
        "subject": "learner:learner-a",
    }
    if available:
        attributes.update(
            state="satisfied" if on else "unsatisfied",
            reasons=[],
            expires_at=None,
            revision=1,
        )
    return {"on": on, "available": available, "attributes": attributes}


STATE: dict[str, Any] = {"revision": 1, "entities": {GATE_UID: gate_state(False)}}

END = object()


class FakeClient:
    """Stands in for DaysideClient.

    The stream reads from one queue across connections: push SseEvents, END
    to close the current connection, or an exception to fail it. A
    connection with nothing queued waits. ``stream_calls`` records the
    Last-Event-ID of each connection.
    """

    def __init__(self) -> None:
        self.manifest_data = copy.deepcopy(MANIFEST)
        self.state_data = copy.deepcopy(STATE)
        self.manifest = AsyncMock(side_effect=lambda: copy.deepcopy(self.manifest_data))
        self.state = AsyncMock(side_effect=lambda: copy.deepcopy(self.state_data))
        self.fire_trigger = AsyncMock(return_value={"accepted": True})
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.stream_calls: list[str | None] = []

    async def stream(self, last_event_id: str | None) -> AsyncIterator[SseEvent]:
        self.stream_calls.append(last_event_id)
        while True:
            item = await self.queue.get()
            if item is END:
                self.queue.task_done()
                return
            if isinstance(item, BaseException):
                self.queue.task_done()
                raise item
            try:
                yield item
            finally:
                self.queue.task_done()

    async def push(self, hass, *items: Any) -> None:
        """Queue items and wait until the coordinator has handled them."""
        for item in items:
            self.queue.put_nowait(item)
        await self.queue.join()
        await hass.async_block_till_done()


def hello(cursor: str) -> SseEvent:
    return SseEvent(cursor, "hello", f'{{"cursor": "{cursor}"}}')


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components in every test."""
    return


@pytest.fixture
def fake_client() -> FakeClient:
    return FakeClient()


@pytest.fixture
def backoff_delays():
    """Records reconnect delays and skips the wait."""
    delays: list[float] = []

    async def record(delay: float) -> None:
        delays.append(delay)
        await asyncio.sleep(0)

    with patch(
        "custom_components.dayside_station.coordinator.backoff_sleep",
        side_effect=record,
    ):
        yield delays


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Dayside Station",
        unique_id=PAIRING_ID,
        data={"url": URL, "token": TOKEN, CONF_PAIRING_ID: PAIRING_ID},
    )


@pytest.fixture
async def setup_entry(hass, config_entry, fake_client, backoff_delays):
    """Set up the entry against the fake client."""
    config_entry.add_to_hass(hass)
    with patch(
        "custom_components.dayside_station.DaysideClient", return_value=fake_client
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        yield config_entry
