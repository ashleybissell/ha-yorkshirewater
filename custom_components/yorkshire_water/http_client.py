"""HTTP client helper."""

from __future__ import annotations

import httpx
from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import create_async_httpx_client


def create_http_client(hass: HomeAssistant) -> httpx.AsyncClient:
    """Return a Home Assistant managed httpx client with its own cookie jar.

    Home Assistant closes the client on shutdown, so callers must not close it.
    A separate client per config entry keeps the login cookies of one account
    out of every other integration's requests.
    """
    return create_async_httpx_client(hass)
