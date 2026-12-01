"""Bearer-Authentifizierung des MCP-Endpunkts (D3), übernommen aus gmx_mail_mcp (dort D25).

Die View nutzt nicht ``requires_auth``: HAs Middleware würde *jede* 401 als fehlgeschlagenen Login zählen – auch die
Anmeldeaufforderung, die ein OAuth-Client (claude.ai) vor dem ersten Token erhält, und Anfragen mit einem nur abgelaufenen
Access-Token (HA-Access-Tokens leben 30 Minuten). Mit ``login_attempts_threshold`` sperrt das sonst nach wenigen
Neuverbindungen die IP des Clients für ganz Home Assistant.

Das Token prüft trotzdem Home Assistant selbst: :meth:`AuthManager.async_validate_access_token` (dieselbe Funktion wie die
HTTP-Middleware) und :func:`async_user_not_allowed_do_auth` (nur lokal erlaubte Benutzer). Nur die Zählung weicht ab:

* kein ``Authorization``-Header               -> 401 mit RFC-9728-Hinweis, nicht gezählt (kein Nachweis vorgelegt);
* echtes HA-Access-Token, nur abgelaufen      -> 401 mit Hinweis, nicht gezählt (Signatur passt zu bestehendem Refresh-Token);
* alles andere, was scheitert                 -> 401, gezählt über HAs ``process_wrong_login`` (IP-Sperre wirkt wie gewohnt).

Gesperrte IPs weist HAs Ban-Middleware ab, bevor dieser Code läuft. Tokens werden nur aus dem Header gelesen – nie aus
Query-String oder signiertem Pfad – und nie geloggt.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum

import jwt
from aiohttp import hdrs, web
from homeassistant.auth import jwt_wrapper
from homeassistant.auth.models import User
from homeassistant.components.http.auth_util import async_user_not_allowed_do_auth
from homeassistant.components.http.ban import process_wrong_login
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError, get_url


class AuthOutcome(StrEnum):
    """Result of checking the Authorization header."""

    OK = "ok"
    MISSING = "missing"  # no Authorization header
    EXPIRED = "expired"  # genuine HA access token past its expiry
    INVALID = "invalid"  # wrong scheme, forged, revoked, unknown, inactive user
    NOT_ALLOWED = "not_allowed"  # valid token of a local-only user from outside


@dataclass(frozen=True, slots=True)
class AuthResult:
    """Outcome and, for ``OK``, the authenticated user."""

    outcome: AuthOutcome
    user: User | None = None

    @property
    def counts_as_failed_login(self) -> bool:
        """Whether HA's failed-login counter (IP ban) must be increased."""
        return self.outcome in (AuthOutcome.INVALID, AuthOutcome.NOT_ALLOWED)


def authenticate(hass: HomeAssistant, request: web.Request) -> AuthResult:
    """Check the bearer token of ``request`` with Home Assistant's own validation."""
    header = request.headers.get(hdrs.AUTHORIZATION)
    if header is None:
        return AuthResult(AuthOutcome.MISSING)
    scheme, _, token = header.partition(" ")
    if scheme != "Bearer" or not token:
        return AuthResult(AuthOutcome.INVALID)

    refresh_token = hass.auth.async_validate_access_token(token)
    if refresh_token is not None:
        if async_user_not_allowed_do_auth(hass, refresh_token.user, request) is not None:
            return AuthResult(AuthOutcome.NOT_ALLOWED)
        return AuthResult(AuthOutcome.OK, refresh_token.user)
    if _is_genuine_but_expired(hass, token):
        return AuthResult(AuthOutcome.EXPIRED)
    return AuthResult(AuthOutcome.INVALID)


def _is_genuine_but_expired(hass: HomeAssistant, token: str) -> bool:
    """Signature valid for an existing refresh token of an active user, and only ``exp`` lies in the past."""
    try:
        claims = jwt_wrapper.unverified_hs256_token_decode(token)
    except jwt.InvalidTokenError:
        return False
    issuer = claims.get("iss")
    expiry = claims.get("exp")
    if not isinstance(issuer, str) or not isinstance(expiry, int | float) or isinstance(expiry, bool):
        return False
    refresh_token = hass.auth.async_get_refresh_token(issuer)
    if refresh_token is None or not refresh_token.user.is_active:
        return False
    try:
        jwt_wrapper.verify_and_decode(
            token, refresh_token.jwt_key, algorithms=["HS256"], issuer=refresh_token.id, options={"verify_exp": False}
        )
    except jwt.InvalidTokenError, jwt.InvalidKeyError:
        return False
    return expiry < time.time()


async def async_unauthorized(hass: HomeAssistant, request: web.Request, result: AuthResult) -> web.Response:
    """401 with the RFC 9728 challenge (as HA sends it); count real failures for the IP ban."""
    if result.counts_as_failed_login:
        await process_wrong_login(request)
    headers: dict[str, str] = {}
    try:
        base = get_url(hass, require_current_request=True)
    except NoURLAvailableError:
        pass  # like HA: omit the header rather than leak a configured URL
    else:
        headers[hdrs.WWW_AUTHENTICATE] = f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"'
    return web.Response(status=401, text="401: Unauthorized", headers=headers)
