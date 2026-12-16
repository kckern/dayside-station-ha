"""Coordinator: the manifest, the gate states and the event stream.

Nothing polls. The first refresh reads the manifest and the state; after
that a background task holds ``/stream`` open and applies what it sends:

- ``state`` merges the changed gate entities into the data
- ``trigger`` fires ``dayside_station_trigger`` on the bus and the matching
  event entity
- ``manifest_changed`` reloads the config entry, which adds and removes
  entities
- ``resync`` re-reads the manifest (reloading if it changed) and the state

The stream reconnects with exponential backoff (1 s up to 60 s) and sends
``Last-Event-ID`` so the server can replay what was missed. Entities stay
available for the first 30 s of an outage, then report unavailable until
the stream is back. A refused token (401) starts the re-auth flow.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import aclosing
import json
from typing import TYPE_CHECKING, Any

from homeassistant.const import CONF_URL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthFailed, DaysideClient, DaysideError, SseEvent
from .const import (
    BACKOFF_INITIAL,
    BACKOFF_MAX,
    DEVICE_NAME,
    DOMAIN,
    EVENT_TRIGGER,
    LOGGER,
    UNAVAILABLE_AFTER,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

type GateStates = dict[str, dict[str, Any]]
type TriggerListener = Callable[[dict[str, Any]], None]

TRIGGER_FIELDS = ("location", "type", "value", "action", "target")
ADMIN_PATH = "/admin/system/integrations/homeassistant/bridge"


async def backoff_sleep(delay: float) -> None:
    """Wait before reconnecting (a seam for tests)."""
    await asyncio.sleep(delay)


def _entity_keys(manifest: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {
        (item.get("platform"), item.get("uniqueId"), item.get("name"))
        for item in manifest.get("entities") or []
        if isinstance(item, dict)
    }


class DaysideCoordinator(DataUpdateCoordinator[GateStates]):
    """Holds one Dayside Station's manifest and gate states."""

    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: DaysideClient
    ) -> None:
        """No update interval: the stream pushes changes."""
        super().__init__(
            hass, LOGGER, config_entry=entry, name=DOMAIN, update_interval=None
        )
        self.client = client
        self.manifest: dict[str, Any] = {"entities": [], "skipped": []}
        self.last_event_id: str | None = None
        self.stream_connected = False
        # False once the stream has been down longer than the grace period.
        self.stream_available = True
        self._unavailable_timer: CALLBACK_TYPE | None = None
        self._trigger_listeners: dict[str, list[TriggerListener]] = {}

    # --- refresh ---------------------------------------------------------

    async def _async_setup(self) -> None:
        self.manifest = await self._call(self.client.manifest)
        for skipped in self.manifest.get("skipped") or []:
            LOGGER.warning(
                "Dayside Station skipped %s: %s",
                skipped.get("uniqueId"),
                skipped.get("reason"),
            )

    async def _async_update_data(self) -> GateStates:
        state = await self._call(self.client.state)
        entities = state.get("entities")
        return dict(entities) if isinstance(entities, dict) else {}

    async def _call(self, method: Callable[[], Any]) -> Any:
        try:
            return await method()
        except AuthFailed as err:
            raise ConfigEntryAuthFailed(
                "Dayside Station refused the token; pair again"
            ) from err
        except DaysideError as err:
            raise UpdateFailed(f"Dayside Station request failed: {err}") from err

    # --- manifest helpers ------------------------------------------------

    def entities_for(self, platform: str) -> list[dict[str, Any]]:
        """The manifest entries of one platform."""
        return [
            item
            for item in self.manifest.get("entities") or []
            if isinstance(item, dict)
            and item.get("platform") == platform
            and isinstance(item.get("uniqueId"), str)
        ]

    @property
    def device_info(self) -> DeviceInfo:
        """One device per config entry."""
        device = self.manifest.get("device") or {}
        return DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.entry_id)},
            name=device.get("name") or DEVICE_NAME,
            manufacturer=DEVICE_NAME,
            configuration_url=self.config_entry.data[CONF_URL].rstrip("/") + ADMIN_PATH,
        )

    @callback
    def async_add_trigger_listener(
        self, unique_id: str, listener: TriggerListener
    ) -> CALLBACK_TYPE:
        """Call ``listener(data)`` each time this trigger fires."""
        listeners = self._trigger_listeners.setdefault(unique_id, [])
        listeners.append(listener)

        @callback
        def remove() -> None:
            listeners.remove(listener)
            if not listeners:
                self._trigger_listeners.pop(unique_id, None)

        return remove

    # --- stream ----------------------------------------------------------

    @callback
    def async_start_stream(self) -> None:
        """Run the stream in a task tied to the entry; unload cancels it."""
        self.config_entry.async_create_background_task(
            self.hass,
            self._stream_loop(),
            name=f"{DOMAIN} stream {self.config_entry.entry_id}",
        )
        self.config_entry.async_on_unload(self._cancel_unavailable_timer)

    async def _stream_loop(self) -> None:
        delay = BACKOFF_INITIAL
        while True:
            try:
                async with aclosing(self.client.stream(self.last_event_id)) as stream:
                    async for event in stream:
                        if event.event == "hello":
                            delay = BACKOFF_INITIAL
                        if not await self._handle(event):
                            return
                LOGGER.debug("Dayside Station closed the stream")
            except AuthFailed:
                LOGGER.warning("Dayside Station refused the token; pair again")
                self._stream_lost()
                self.config_entry.async_start_reauth(self.hass)
                return
            except DaysideError as err:
                LOGGER.debug("Dayside Station stream failed: %s", err)
            except Exception:
                LOGGER.exception("Unexpected error in the Dayside Station stream")
            self._stream_lost()
            LOGGER.debug("Reconnecting to Dayside Station in %s s", delay)
            await backoff_sleep(delay)
            delay = min(delay * 2, BACKOFF_MAX)

    async def _handle(self, event: SseEvent) -> bool:
        """Apply one message. Returns False once the entry is reloading."""
        try:
            payload = json.loads(event.data) if event.data else {}
        except ValueError:
            LOGGER.warning("Ignoring an unreadable %s message", event.event)
            payload = {}
        if not isinstance(payload, dict):
            payload = {}

        if event.event == "hello":
            first = self.last_event_id is None
            if event.id:
                self.last_event_id = event.id
            self._stream_up()
            # On the first connect, or after a failed read, re-read the
            # state so nothing between the last read and now is lost.
            if first or not self.last_update_success:
                await self.async_refresh()
            return True

        keep_going = True
        if event.event == "state":
            self._merge_state(payload.get("entities"))
        elif event.event == "trigger":
            self._fire_trigger(payload)
        elif event.event == "manifest_changed":
            LOGGER.debug("Dayside Station manifest changed; reloading")
            self._schedule_reload()
            keep_going = False
        elif event.event == "resync":
            keep_going = await self._resync()
        if event.id:
            self.last_event_id = event.id
        return keep_going

    def _merge_state(self, entities: Any) -> None:
        if not isinstance(entities, dict) or not entities:
            return
        self.async_set_updated_data({**(self.data or {}), **entities})

    def _fire_trigger(self, payload: dict[str, Any]) -> None:
        unique_id = payload.get("uniqueId")
        if not isinstance(unique_id, str):
            return
        raw = payload.get("data")
        data = {key: (raw or {}).get(key) for key in TRIGGER_FIELDS}
        name = next(
            (
                item.get("name")
                for item in self.entities_for("event")
                if item["uniqueId"] == unique_id
            ),
            None,
        )
        self.hass.bus.async_fire(
            EVENT_TRIGGER,
            {
                "entry_id": self.config_entry.entry_id,
                "unique_id": unique_id,
                "name": name,
                **data,
            },
        )
        for listener in list(self._trigger_listeners.get(unique_id, ())):
            listener(data)

    async def _resync(self) -> bool:
        manifest = await self.client.manifest()
        if _entity_keys(manifest) != _entity_keys(self.manifest):
            LOGGER.debug("Dayside Station manifest differs after resync; reloading")
            self._schedule_reload()
            return False
        self.manifest = manifest
        await self.async_refresh()
        return True

    def _schedule_reload(self) -> None:
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    # --- availability ----------------------------------------------------

    def _stream_up(self) -> None:
        self._cancel_unavailable_timer()
        self.stream_connected = True
        if not self.stream_available:
            self.stream_available = True
            self.async_update_listeners()

    def _stream_lost(self) -> None:
        self.stream_connected = False
        if self.stream_available and self._unavailable_timer is None:
            self._unavailable_timer = async_call_later(
                self.hass, UNAVAILABLE_AFTER, self._grace_expired
            )

    @callback
    def _grace_expired(self, _now: Any) -> None:
        self._unavailable_timer = None
        if self.stream_connected:
            return
        self.stream_available = False
        self.async_update_listeners()

    @callback
    def _cancel_unavailable_timer(self) -> None:
        if self._unavailable_timer is not None:
            self._unavailable_timer()
            self._unavailable_timer = None
