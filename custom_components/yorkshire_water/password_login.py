"""Sign in to Yorkshire Water with an email and password.

This follows the same form post the website's own login page makes: load the
login page, read its anti-forgery token, post the email and password, and
expect a redirect. The result is the identity-provider session cookies, which
are handed to the pyyorkshirewater client exactly like cookies pasted by hand.

The login form has a reCAPTCHA field. It is sent empty, which works only while
Yorkshire Water does not enforce it. If it starts being enforced, the login
fails and the user falls back to pasting cookies.
"""

from __future__ import annotations

import re

import httpx
from homeassistant.core import HomeAssistant

from .http_client import create_http_client

LOGIN_URL = "https://login.yorkshirewater.com"
LOGIN_PAGE = f"{LOGIN_URL}/account/LoginSignup"
REDIRECT_URL = "https://my.yorkshirewater.com/account"
COOKIE_DOMAIN = "login.yorkshirewater.com"

_INPUT_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_NAME_RE = re.compile(r'name\s*=\s*["\']__RequestVerificationToken["\']', re.IGNORECASE)
_VALUE_RE = re.compile(r'value\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)


class PasswordLoginError(Exception):
    """Login failed. `reason` is a config-flow error key."""

    def __init__(self, reason: str, message: str = "") -> None:
        """Store the reason."""
        super().__init__(message or reason)
        self.reason = reason


def extract_csrf_token(html: str) -> str | None:
    """Return the anti-forgery token from the login form, if present."""
    for tag in _INPUT_RE.findall(html):
        if _NAME_RE.search(tag) and (match := _VALUE_RE.search(tag)):
            return match.group(1)
    return None


async def async_password_login(
    hass: HomeAssistant, email: str, password: str
) -> dict[str, str]:
    """Log in and return the identity-provider cookies."""
    http = create_http_client(hass)
    try:
        page = await http.get(LOGIN_PAGE)
        if page.status_code != 200:
            raise PasswordLoginError("cannot_connect", f"login page HTTP {page.status_code}")
        token = extract_csrf_token(page.text)
        if token is None:
            raise PasswordLoginError("login_page_changed")
        response = await http.post(
            LOGIN_PAGE,
            data={
                "Email": email,
                "Password": password,
                "__RequestVerificationToken": token,
                "g-recaptcha-response": "",
                "RedirectUrl": REDIRECT_URL,
            },
            headers={"Origin": LOGIN_URL, "Referer": LOGIN_PAGE},
        )
        if response.status_code != 302:
            # The site re-shows the form (HTTP 200) for bad credentials.
            raise PasswordLoginError("invalid_auth", f"login HTTP {response.status_code}")
        cookies = {
            c.name: c.value
            for c in http.cookies.jar
            if c.value and c.domain.lstrip(".") in (COOKIE_DOMAIN, "yorkshirewater.com")
        }
        if not cookies:
            raise PasswordLoginError("login_page_changed", "no session cookies returned")
        return cookies
    except httpx.HTTPError as err:
        raise PasswordLoginError("cannot_connect", str(err)) from err
