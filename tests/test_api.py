"""Tests for the API client and the Server-Sent Events parser."""

from __future__ import annotations

import asyncio
import json

from aiohttp import web
import pytest

from custom_components.dayside_station.api import (
    ApiError,
    AuthFailed,
    CannotConnect,
    DaysideClient,
    InvalidCode,
    RateLimited,
    SseEvent,
    SseParser,
)

PREFIX = "/api/v1/home-assistant"


def parse(*chunks: bytes) -> list[SseEvent]:
    parser = SseParser()
    events: list[SseEvent] = []
    for chunk in chunks:
        events.extend(parser.feed(chunk))
    return events


# --- parser -----------------------------------------------------------------

CANNED = (
    b"id: e1.0\nevent: hello\ndata: {\"cursor\":\"e1.0\"}\n\n"
    b": ping\n\n"
    b"id: e1.1\nevent: state\ndata: {\"type\":\"state\",\n"
    b"data: \"entities\":{}}\n\n"
    b"id: e1.2\nevent: manifest_changed\ndata: {\"type\":\"manifest_changed\"}\n\n"
)
EXPECTED = [
    SseEvent("e1.0", "hello", '{"cursor":"e1.0"}'),
    SseEvent("e1.1", "state", '{"type":"state",\n"entities":{}}'),
    SseEvent("e1.2", "manifest_changed", '{"type":"manifest_changed"}'),
]


def test_parses_events_and_skips_ping_comments() -> None:
    assert parse(CANNED) == EXPECTED


def test_events_are_plain_tuples() -> None:
    assert parse(b"id: 1\nevent: x\ndata: y\n\n") == [("1", "x", "y")]


def test_crlf_and_lone_cr_line_endings() -> None:
    assert parse(CANNED.replace(b"\n", b"\r\n")) == EXPECTED
    assert parse(CANNED.replace(b"\n", b"\r")) == EXPECTED


@pytest.mark.parametrize("size", [1, 2, 3, 7, 16])
def test_chunks_split_anywhere(size: int) -> None:
    chunks = [CANNED[i : i + size] for i in range(0, len(CANNED), size)]
    assert parse(*chunks) == EXPECTED


def test_crlf_split_between_reads() -> None:
    raw = CANNED.replace(b"\n", b"\r\n")
    cut = raw.index(b"\r\n") + 1  # chunk ends on the CR, next starts on the LF
    assert parse(raw[:cut], raw[cut:]) == EXPECTED


def test_multibyte_character_split_between_reads() -> None:
    raw = "event: trigger\ndata: café\n\n".encode()
    cut = raw.index("é".encode()) + 1
    assert parse(raw[:cut], raw[cut:]) == [SseEvent(None, "trigger", "café")]


def test_incomplete_event_is_not_dispatched() -> None:
    parser = SseParser()
    assert parser.feed(b"id: 1\nevent: state\ndata: {}\n") == []
    assert parser.feed(b"\n") == [SseEvent("1", "state", "{}")]


def test_field_rules() -> None:
    # No space after the colon, a field with no colon, unknown fields, the
    # default event type, and the id carried over from the last event.
    raw = b"id:7\ndata:a\ndata\nretry: 10\nfoo: bar\n\ndata: b\n\n"
    assert parse(raw) == [
        SseEvent("7", "message", "a\n"),
        SseEvent("7", "message", "b"),
    ]


def test_block_without_data_is_dropped_but_keeps_its_id() -> None:
    assert parse(b"id: 9\nevent: x\n\ndata: y\n\n") == [SseEvent("9", "message", "y")]


def test_id_with_nul_is_ignored() -> None:
    assert parse(b"id: 1\x002\ndata: y\n\n") == [SseEvent(None, "message", "y")]


# --- client -----------------------------------------------------------------


@pytest.fixture
async def server(socket_enabled, aiohttp_client):
    """A stand-in Dayside Station on the loopback interface."""
    seen: dict[str, object] = {"requests": []}
    routes = web.RouteTableDef()

    def authorized(request: web.Request) -> bool:
        return request.headers.get("Authorization") == "Bearer good-token"

    def unauthorized() -> web.Response:
        return web.json_response(
            {"error": "no", "code": "HA_TOKEN_INVALID"}, status=401
        )

    @routes.post(f"{PREFIX}/pair")
    async def pair(request: web.Request) -> web.Response:
        body = await request.json()
        seen["requests"].append(("pair", body, request.headers.get("Authorization")))
        if body["code"] == "RATE":
            return web.json_response(
                {"error": "slow", "code": "PAIRING_RATE_LIMITED"},
                status=429,
                headers={"Retry-After": "42"},
            )
        if body["code"] != "ABCD2345":
            return web.json_response(
                {"error": "bad", "code": "PAIRING_CODE_INVALID"}, status=401
            )
        return web.json_response({"token": "good-token", "pairingId": "p-1"})

    @routes.get(f"{PREFIX}/manifest")
    async def manifest(request: web.Request) -> web.Response:
        if not authorized(request):
            return unauthorized()
        return web.json_response({"device": {}, "entities": [], "skipped": []})

    @routes.get(f"{PREFIX}/state")
    async def state(request: web.Request) -> web.Response:
        if not authorized(request):
            return unauthorized()
        return web.json_response({"revision": 3, "entities": {}})

    @routes.post(f"{PREFIX}/triggers/{{uid}}")
    async def trigger(request: web.Request) -> web.Response:
        if not authorized(request):
            return unauthorized()
        uid = request.match_info["uid"]
        seen["requests"].append(("trigger", uid, request.raw_path))
        if uid == "busy":
            return web.json_response(
                {"error": "slow", "code": "TRIGGER_RATE_LIMITED"},
                status=429,
                headers={"Retry-After": "2"},
            )
        if uid == "missing":
            return web.json_response(
                {"error": "no", "code": "TRIGGER_NOT_EXPOSED"}, status=404
            )
        return web.json_response({"accepted": True}, status=202)

    @routes.get(f"{PREFIX}/stream")
    async def stream(request: web.Request) -> web.StreamResponse:
        if not authorized(request):
            return unauthorized()
        seen["last_event_id"] = request.headers.get("Last-Event-ID")
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for i in range(0, len(CANNED), 5):
            await response.write(CANNED[i : i + 5])
            await asyncio.sleep(0)
        await response.write_eof()
        return response

    app = web.Application()
    app.add_routes(routes)
    client = await aiohttp_client(app)
    seen["client"] = client
    seen["base"] = str(client.make_url("")).rstrip("/")
    return seen


def make_client(server, token: str | None = "good-token") -> DaysideClient:
    return DaysideClient(server["client"].session, server["base"] + "/", token)


async def test_pair(server) -> None:
    result = await make_client(server, token=None).pair("ABCD2345", "Kitchen HA")
    assert result == {"token": "good-token", "pairingId": "p-1"}
    assert server["requests"][-1] == (
        "pair",
        {"code": "ABCD2345", "label": "Kitchen HA"},
        None,
    )


async def test_pair_bad_code(server) -> None:
    with pytest.raises(InvalidCode):
        await make_client(server, token=None).pair("WRONG", "x")


async def test_pair_rate_limited(server) -> None:
    with pytest.raises(RateLimited) as err:
        await make_client(server, token=None).pair("RATE", "x")
    assert err.value.retry_after == 42


async def test_manifest_and_state(server) -> None:
    client = make_client(server)
    assert await client.manifest() == {"device": {}, "entities": [], "skipped": []}
    assert await client.state() == {"revision": 3, "entities": {}}


async def test_auth_failed_on_401(server) -> None:
    client = make_client(server, token="revoked")
    with pytest.raises(AuthFailed):
        await client.manifest()
    with pytest.raises(AuthFailed):
        await client.state()
    with pytest.raises(AuthFailed):
        await client.fire_trigger("anything")
    with pytest.raises(AuthFailed):
        async for _ in client.stream(None):
            pass


async def test_fire_trigger_quotes_the_unique_id(server) -> None:
    await make_client(server).fire_trigger("trigger__den/1__nfc__04a1")
    kind, uid, raw_path = server["requests"][-1]
    assert kind == "trigger"
    assert uid == "trigger__den/1__nfc__04a1"
    assert raw_path.endswith("/triggers/trigger__den%2F1__nfc__04a1")


async def test_fire_trigger_rate_limited(server) -> None:
    with pytest.raises(RateLimited) as err:
        await make_client(server).fire_trigger("busy")
    assert err.value.retry_after == 2


async def test_fire_trigger_other_error(server) -> None:
    with pytest.raises(ApiError) as err:
        await make_client(server).fire_trigger("missing")
    assert err.value.status == 404
    assert err.value.code == "TRIGGER_NOT_EXPOSED"


async def test_stream_parses_and_sends_last_event_id(server) -> None:
    events = [e async for e in make_client(server).stream("e1.0")]
    assert events == EXPECTED
    assert server["last_event_id"] == "e1.0"


async def test_stream_without_last_event_id(server) -> None:
    events = [e async for e in make_client(server).stream(None)]
    assert events == EXPECTED
    assert server["last_event_id"] is None


async def test_cannot_connect(server) -> None:
    await server["client"].server.close()
    with pytest.raises(CannotConnect):
        await make_client(server).manifest()


def test_events_carry_json() -> None:
    (event,) = parse(b'event: trigger\ndata: {"uniqueId": "u"}\n\n')
    assert json.loads(event.data) == {"uniqueId": "u"}
