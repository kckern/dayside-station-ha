"""Constants for the Dayside Station integration."""

from __future__ import annotations

import logging
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "dayside_station"
LOGGER = logging.getLogger(__package__)

CONF_CODE: Final = "code"
CONF_PAIRING_ID: Final = "pairing_id"

API_PREFIX: Final = "/api/v1/home-assistant"
DEFAULT_LABEL: Final = "Home Assistant"
DEVICE_NAME: Final = "Dayside Station"

# Fired on the Home Assistant bus for each outbound trigger.
EVENT_TRIGGER: Final = "dayside_station_trigger"
EVENT_TYPE_FIRED: Final = "fired"

# Stream reconnect backoff, in seconds.
BACKOFF_INITIAL: Final = 1.0
BACKOFF_MAX: Final = 60.0
# Entities report unavailable once the stream has been down this long.
UNAVAILABLE_AFTER: Final = 30.0
# The server sends a ping comment every 25 s; a read gap this long means the
# connection is gone even when the socket has not said so.
STREAM_READ_TIMEOUT: Final = 75.0
REQUEST_TIMEOUT: Final = 15.0

PLATFORMS: Final = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.EVENT]
