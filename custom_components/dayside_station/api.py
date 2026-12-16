"""HTTP client for the Dayside Station Home Assistant bridge.

Every route lives under ``/api/v1/home-assistant``. ``/pair`` takes a pairing
code and returns a bearer token; every other route sends that token. The
stream is Server-Sent Events, parsed here into ``SseEvent`` tuples.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, NamedTuple
from urllib.parse import quote

import aiohttp

from .const import API_PREFIX, REQUEST_TIMEOUT, STREAM_READ_TIMEOUT


class DaysideError(Exception):
    """Base error for the Dayside Station client."""


class CannotConnect(DaysideError):
    """The server could not be reached, or the connection broke."""


class AuthFailed(DaysideError):
    """The bearer token was refused (401). The pairing must be redone."""


class InvalidCode(DaysideError):
    """The pairing code is unknown, used or expired."""


class RateLimited(DaysideError):
    """The server answered 429."""

    def __init__(self, message: str, retry_after: int) -> None:
        """Keep the server's Retry-After, in seconds."""
        super().__init__(message)
        self.retry_after = retry_after


class ApiError(DaysideError):
    """Any other unexpected answer."""

    def __init__(self, status: int, code: str | None, message: str) -> None:
        """Keep the status and the server's error code."""
        super().__init__(f"{status} {code or ''} {message}".strip())
        self.status = status
        self.code = code


class SseEvent(NamedTuple):
    """One dispatched Server-Sent Event."""

    id: str | None
    event: str
    data: str


class SseParser:
    """Incremental Server-Sent Events parser (WHATWG event-stream rules).

    Feed it raw bytes as they arrive; it returns the events completed by
    each chunk. Lines end in LF, CRLF or a lone CR, and a chunk may end
    anywhere, including between the CR and LF of one line ending. Comment
    lines (``: ping``) are skipped. The last event id carries over to later
    events, as in the spec.
    """

    def __init__(self) -> None:
        """Start with empty buffers."""
        self._buffer = b""
        self._skip_lf = False
        self._data: list[str] = []
        self._event = ""
        self._last_id: str | None = None

    def feed(self, chunk: bytes) -> list[SseEvent]:
        """Consume bytes and return the events they complete."""
        if self._skip_lf and chunk:
            if chunk.startswith(b"\n"):
                chunk = chunk[1:]
            self._skip_lf = False
        self._buffer += chunk
        events: list[SseEvent] = []
        while True:
            cr = self._buffer.find(b"\r")
            lf = self._buffer.find(b"\n")
            if cr < 0 and lf < 0:
                break
            if cr < 0 or (0 <= lf < cr):
                line, self._buffer = self._buffer[:lf], self._buffer[lf + 1 :]
            else:
                line = self._buffer[:cr]
                if cr + 1 < len(self._buffer):
                    skip = 2 if self._buffer[cr + 1 : cr + 2] == b"\n" else 1
                    self._buffer = self._buffer[cr + skip :]
                else:
                    # A CR at the end of the chunk: the LF may follow later.
                    self._buffer = b""
                    self._skip_lf = True
            if (
                event := self._line(line.decode("utf-8", errors="replace"))
            ) is not None:
                events.append(event)
        return events

    def _line(self, line: str) -> SseEvent | None:
        if not line:
            return self._dispatch()
        if line.startswith(":"):
            return None
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "data":
            self._data.append(value)
        elif field == "event":
            self._event = value
        elif field == "id":
            if "\x00" not in value:
                self._last_id = value
        return None

    def _dispatch(self) -> SseEvent | None:
        data, event = self._data, self._event
        self._data, self._event = [], ""
        if not data:
            return None
        return SseEvent(self._last_id, event or "message", "\n".join(data))


class DaysideClient:
    """Talks to one Dayside Station."""

    def __init__(
        self, session: aiohttp.ClientSession, base_url: str, token: str | None = None
    ) -> None:
        """Use Home Assistant's shared session."""
        self._session = session
        self._base = base_url.rstrip("/") + API_PREFIX
        self._token = token

    def _headers(self, auth: bool = True) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if auth and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def pair(self, code: str, label: str) -> dict[str, Any]:
        """Redeem a pairing code. Returns ``{token, pairingId}``."""
        try:
            return await self._request(
                "POST", "/pair", json={"code": code, "label": label}, auth=False
            )
        except AuthFailed as err:
            raise InvalidCode(str(err)) from err

    async def manifest(self) -> dict[str, Any]:
        """Return ``{device, entities, skipped}``."""
        return await self._request("GET", "/manifest")

    async def state(self) -> dict[str, Any]:
        """Return ``{revision, entities}``."""
        return await self._request("GET", "/state")

    async def fire_trigger(self, unique_id: str) -> dict[str, Any]:
        """Press an inbound trigger. The server answers 202 ``{accepted}``."""
        return await self._request("POST", f"/triggers/{quote(unique_id, safe='')}")

    async def stream(self, last_event_id: str | None) -> AsyncIterator[SseEvent]:
        """Yield events from ``/stream`` until the server closes it.

        Raises ``AuthFailed`` on 401 and ``CannotConnect`` when the
        connection fails or goes idle past the read timeout.
        """
        headers = self._headers()
        headers["Accept"] = "text/event-stream"
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        timeout = aiohttp.ClientTimeout(
            total=None, sock_connect=REQUEST_TIMEOUT, sock_read=STREAM_READ_TIMEOUT
        )
        parser = SseParser()
        try:
            async with self._session.get(
                self._base + "/stream", headers=headers, timeout=timeout
            ) as resp:
                await self._raise_for_status(resp)
                async for chunk in resp.content.iter_any():
                    for event in parser.feed(chunk):
                        yield event
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(f"Stream failed: {err!r}") from err

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        auth: bool = True,
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                self._base + path,
                json=json,
                headers=self._headers(auth),
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as resp:
                await self._raise_for_status(resp)
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(f"{method} {path} failed: {err!r}") from err

    @staticmethod
    async def _raise_for_status(resp: aiohttp.ClientResponse) -> None:
        if 200 <= resp.status < 300:
            return
        code: str | None = None
        message = resp.reason or ""
        try:
            body = await resp.json(content_type=None)
        except ValueError, aiohttp.ClientError:
            body = None
        if isinstance(body, dict):
            code = body.get("code")
            message = body.get("error") or message
        if resp.status == 401:
            raise AuthFailed(message)
        if resp.status == 429:
            try:
                retry_after = max(1, int(resp.headers.get("Retry-After", "1")))
            except ValueError:
                retry_after = 1
            raise RateLimited(message, retry_after)
        raise ApiError(resp.status, code, message)
