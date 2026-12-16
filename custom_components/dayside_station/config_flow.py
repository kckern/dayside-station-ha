"""Config flow: pair with a code, re-pair on a refused token, change the URL."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .api import (
    AuthFailed,
    DaysideClient,
    DaysideError,
    InvalidCode,
    RateLimited,
)
from .const import (
    CONF_CODE,
    CONF_PAIRING_ID,
    DEFAULT_LABEL,
    DEVICE_NAME,
    DOMAIN,
    LOGGER,
)


def _normalize_url(value: str) -> str | None:
    """``http(s)://host[:port][/path]`` without a trailing slash, or None."""
    url = value.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return url


class DaysideStationConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Dayside Station."""

    VERSION = 1

    async def _pair(
        self, url: str, code: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Redeem a code. Returns the pairing or an error key."""
        client = DaysideClient(async_get_clientsession(self.hass), url)
        label = self.hass.config.location_name or DEFAULT_LABEL
        try:
            result = await client.pair(code.strip(), label)
        except InvalidCode:
            return None, "invalid_code"
        except RateLimited:
            return None, "rate_limited"
        except DaysideError:
            return None, "cannot_connect"
        except Exception:
            LOGGER.exception("Unexpected error while pairing with Dayside Station")
            return None, "unknown"
        if not isinstance(result.get("token"), str) or not isinstance(
            result.get("pairingId"), str
        ):
            return None, "cannot_connect"
        return result, None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the Dayside Station address and a pairing code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            if url is None:
                errors[CONF_URL] = "invalid_url"
            else:
                self._async_abort_entries_match({CONF_URL: url})
                result, error = await self._pair(url, user_input[CONF_CODE])
                if error:
                    errors["base"] = error
                else:
                    await self.async_set_unique_id(result["pairingId"])
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=DEVICE_NAME,
                        data={
                            CONF_URL: url,
                            CONF_TOKEN: result["token"],
                            CONF_PAIRING_ID: result["pairingId"],
                        },
                    )
        schema = self.add_suggested_values_to_schema(
            vol.Schema({vol.Required(CONF_URL): str, vol.Required(CONF_CODE): str}),
            {CONF_URL: (user_input or {}).get(CONF_URL, "")},
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The token was refused: pair again with a new code."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new pairing code."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            result, error = await self._pair(
                entry.data[CONF_URL], user_input[CONF_CODE]
            )
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=result["pairingId"],
                    data_updates={
                        CONF_TOKEN: result["token"],
                        CONF_PAIRING_ID: result["pairingId"],
                    },
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
            description_placeholders={"url": entry.data[CONF_URL]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address. The pairing token must still be accepted there."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            if url is None:
                errors[CONF_URL] = "invalid_url"
            else:
                client = DaysideClient(
                    async_get_clientsession(self.hass), url, entry.data[CONF_TOKEN]
                )
                try:
                    await client.manifest()
                except AuthFailed:
                    errors["base"] = "invalid_auth"
                except DaysideError:
                    errors["base"] = "cannot_connect"
                except Exception:
                    LOGGER.exception("Unexpected error while checking Dayside Station")
                    errors["base"] = "unknown"
                else:
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_URL: url}
                    )
        schema = self.add_suggested_values_to_schema(
            vol.Schema({vol.Required(CONF_URL): str}),
            {CONF_URL: (user_input or {}).get(CONF_URL, entry.data[CONF_URL])},
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors
        )
