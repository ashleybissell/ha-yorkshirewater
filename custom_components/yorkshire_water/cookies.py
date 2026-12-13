"""Parse Yorkshire Water login cookies pasted by the user.

Accepted formats:

* A ``Cookie`` request header value: ``idsrv=...; idsrv.session=...``
  (a leading ``Cookie:`` is ignored).
* A JSON object of ``{"name": "value"}`` pairs.
* A JSON array as exported by browser extensions such as Cookie-Editor,
  ``[{"name": ..., "value": ..., "domain": ...}, ...]``. Only cookies sent to
  ``login.yorkshirewater.com`` are kept.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from yorkshirewater_client.const import IDP_BASE_URL

IDP_COOKIE_DOMAIN = urlparse(IDP_BASE_URL).hostname or "login.yorkshirewater.com"


def _domain_matches(domain: str) -> bool:
    domain = domain.strip().lstrip(".").lower()
    if not domain:
        return True
    return IDP_COOKIE_DOMAIN == domain or IDP_COOKIE_DOMAIN.endswith(f".{domain}")


def _from_list(items: list[Any]) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        value = item.get("value")
        if not name or value in (None, ""):
            continue
        if not _domain_matches(str(item.get("domain", ""))):
            continue
        cookies[str(name)] = str(value)
    return cookies


def parse_cookies(raw: str) -> dict[str, str]:
    """Return a cookie dict, raising ValueError if nothing usable is found."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("empty")

    cookies: dict[str, str]
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as err:
            raise ValueError("invalid json") from err
        if isinstance(data, dict) and isinstance(data.get("cookies"), list):
            data = data["cookies"]
        if isinstance(data, list):
            cookies = _from_list(data)
        elif isinstance(data, dict):
            cookies = {
                str(k): str(v)
                for k, v in data.items()
                if v not in (None, "") and not isinstance(v, (dict, list))
            }
        else:
            cookies = {}
    else:
        if text.lower().startswith("cookie:"):
            text = text[len("cookie:") :]
        cookies = {}
        for part in text.replace("\n", ";").split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name.strip() and value.strip():
                cookies[name.strip()] = value.strip()

    if not cookies:
        raise ValueError("no cookies found")
    return cookies
