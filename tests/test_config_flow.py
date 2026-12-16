"""Tests for the config flow."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.dayside_station.api import (
    AuthFailed,
    CannotConnect,
    InvalidCode,
    RateLimited,
)
from custom_components.dayside_station.const import CONF_PAIRING_ID, DOMAIN

from .conftest import PAIRING_ID, TOKEN, URL

CLIENT = "custom_components.dayside_station.config_flow.DaysideClient"


@pytest.fixture
def flow_client():
    """The client the flow builds."""
    client = AsyncMock()
    client.pair.return_value = {"token": "token-new", "pairingId": "pairing-new"}
    client.manifest.return_value = {"device": {}, "entities": [], "skipped": []}
    with patch(CLIENT, return_value=client) as factory:
        client.factory = factory
        yield client


@pytest.fixture(autouse=True)
def no_setup():
    """Creating or reloading an entry does not set it up."""
    with patch(
        "custom_components.dayside_station.async_setup_entry", return_value=True
    ):
        yield


async def start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def test_user_flow_creates_entry(hass: HomeAssistant, flow_client) -> None:
    result = await start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": " http://dayside.test:3111/ ", "code": " abcd-2345 "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dayside Station"
    assert result["data"] == {
        "url": "http://dayside.test:3111",
        "token": "token-new",
        CONF_PAIRING_ID: "pairing-new",
    }
    assert result["result"].unique_id == "pairing-new"
    flow_client.pair.assert_awaited_once()
    code, label = flow_client.pair.await_args.args
    assert code == "abcd-2345"
    assert label
    assert flow_client.factory.call_args.args[1] == "http://dayside.test:3111"


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (InvalidCode("bad"), "invalid_code"),
        (CannotConnect("down"), "cannot_connect"),
        (RateLimited("slow", 30), "rate_limited"),
        (ValueError("boom"), "unknown"),
    ],
)
async def test_user_flow_errors_then_recovers(
    hass: HomeAssistant, flow_client, error, key
) -> None:
    flow_client.pair.side_effect = error
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL, "code": "WRONG"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": key}

    flow_client.pair.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL, "code": "ABCD2345"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_rejects_url_without_scheme(
    hass: HomeAssistant, flow_client
) -> None:
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "dayside.test:3111", "code": "ABCD2345"}
    )
    assert result["errors"] == {"url": "invalid_url"}
    flow_client.pair.assert_not_awaited()


async def test_user_flow_aborts_for_configured_url(
    hass: HomeAssistant, config_entry, flow_client
) -> None:
    config_entry.add_to_hass(hass)
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL + "/", "code": "ABCD2345"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    flow_client.pair.assert_not_awaited()


async def test_reauth_replaces_token(
    hass: HomeAssistant, config_entry, flow_client
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    flow_client.pair.side_effect = InvalidCode("bad")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "WRONG"}
    )
    assert result["errors"] == {"base": "invalid_code"}

    flow_client.pair.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "ABCD2345"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data == {
        "url": URL,
        "token": "token-new",
        CONF_PAIRING_ID: "pairing-new",
    }
    assert config_entry.unique_id == "pairing-new"
    assert flow_client.factory.call_args.args[1] == URL


async def test_reconfigure_changes_url(
    hass: HomeAssistant, config_entry, flow_client
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"

    flow_client.manifest.side_effect = AuthFailed("no")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "https://other.test"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    flow_client.manifest.side_effect = CannotConnect("down")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "https://other.test"}
    )
    assert result["errors"] == {"base": "cannot_connect"}

    flow_client.manifest.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "https://other.test/"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        "url": "https://other.test",
        "token": TOKEN,
        CONF_PAIRING_ID: PAIRING_ID,
    }
    assert flow_client.factory.call_args.args[1:] == ("https://other.test", TOKEN)
