"""Config-Flow: OAuth2-Handshake gegen Microsoft (/consumers/), erlaubter Benutzer (D13), Reauth, Options-Dialog."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from aiohttp import ClientError
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.onedrive_mcp.const import CONF_ALLOWED_USER, DOMAIN, GRAPH_BASE_URL, OAUTH2_AUTHORIZE, OAUTH2_TOKEN

from .conftest import CLIENT_ID, CLIENT_SECRET, DRIVE_ID, DRIVE_RESPONSE, OWNER_NAME

REDIRECT_URI = "https://example.com/auth/external/callback"
DRIVE_URL = f"{GRAPH_BASE_URL}/me/drive"
NEW_TOKEN = {
    "access_token": "new-access-token",
    "refresh_token": "new-refresh-token",
    "token_type": "Bearer",
    "expires_in": 3600,
    "scope": "Files.ReadWrite.All openid",
}

pytestmark = pytest.mark.usefixtures("current_request_with_host", "setup_credentials")


async def _start_and_authorize(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    flow_result: dict[str, Any],
) -> str:
    """Prüft die Authorize-URL und simuliert Microsofts Rücksprung auf den Callback. Gibt die flow_id zurück."""
    assert flow_result["type"] is FlowResultType.EXTERNAL_STEP
    state = config_entry_oauth2_flow._encode_jwt(hass, {"flow_id": flow_result["flow_id"], "redirect_uri": REDIRECT_URI})

    url = urlparse(flow_result["url"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == OAUTH2_AUTHORIZE
    assert "/consumers/" in url.path
    query = parse_qs(url.query)
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT_URI]
    assert query["state"] == [state]
    assert query["scope"] == ["Files.ReadWrite.All offline_access openid"]
    assert query["prompt"] == ["select_account"]

    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == HTTPStatus.OK
    assert resp.headers["content-type"] == "text/html; charset=utf-8"
    return flow_result["flow_id"]


async def test_full_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mcp_user: MockUser,
    other_admin: MockUser,
) -> None:
    """Login -> Token -> GET /me/drive -> Benutzerauswahl -> Entry mit Token, Laufwerks-ID und erlaubtem Benutzer."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)

    aioclient_mock.post(OAUTH2_TOKEN, json=NEW_TOKEN)
    aioclient_mock.get(DRIVE_URL, json=DRIVE_RESPONSE)

    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "allowed_user"
    # Auswahl: Nicht-Administratoren zuerst, Administratoren gekennzeichnet, keine Systembenutzer.
    options = result["data_schema"].schema[CONF_ALLOWED_USER].config["options"]
    labels = [option["label"] for option in options]
    assert labels.index("MCP client") < labels.index("Admin (Administrator)")
    assert {option["value"] for option in options} >= {mcp_user.id, other_admin.id}
    assert all(not user.system_generated for user in await hass.auth.async_get_users() if user.id in {o["value"] for o in options})

    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_ALLOWED_USER: mcp_user.id})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"OneDrive MCP ({OWNER_NAME})"
    assert result["result"].unique_id == DRIVE_ID
    data = result["data"]
    assert data["auth_implementation"] == DOMAIN
    assert data["token"]["access_token"] == "new-access-token"
    assert data["token"]["refresh_token"] == "new-refresh-token"
    assert "expires_at" in data["token"]
    assert data[CONF_ALLOWED_USER] == mcp_user.id

    # Token-Anfrage: Authorization-Code-Grant mit den hinterlegten Anmeldedaten.
    token_calls = [call for call in aioclient_mock.mock_calls if str(call[1]) == OAUTH2_TOKEN]
    assert len(token_calls) == 1
    posted = token_calls[0][2]
    assert posted["grant_type"] == "authorization_code"
    assert posted["code"] == "abcd"
    assert posted["redirect_uri"] == REDIRECT_URI
    assert posted["client_id"] == CLIENT_ID
    assert posted["client_secret"] == CLIENT_SECRET

    # Graph-Aufruf mit dem neuen Access-Token.
    drive_calls = [call for call in aioclient_mock.mock_calls if call[1].path == "/v1.0/me/drive"]
    assert len(drive_calls) == 1
    assert drive_calls[0][3]["Authorization"] == "Bearer new-access-token"

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1


async def test_title_without_display_name(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mcp_user: MockUser,
) -> None:
    """Ohne Anzeigenamen heißt der Entry schlicht „OneDrive MCP"."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)
    aioclient_mock.post(OAUTH2_TOKEN, json=NEW_TOKEN)
    aioclient_mock.get(DRIVE_URL, json={"id": DRIVE_ID, "driveType": "personal"})

    await hass.config_entries.flow.async_configure(flow_id)
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_ALLOWED_USER: mcp_user.id})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "OneDrive MCP"


async def test_already_configured(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Dasselbe OneDrive ein zweites Mal: Abbruch, kein zweiter Entry."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)
    aioclient_mock.post(OAUTH2_TOKEN, json=NEW_TOKEN)
    aioclient_mock.get(DRIVE_URL, json=DRIVE_RESPONSE)

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.parametrize(
    "drive_mock",
    [
        {"status": HTTPStatus.UNAUTHORIZED, "json": {"error": {"code": "InvalidAuthenticationToken"}}},
        {"status": HTTPStatus.INTERNAL_SERVER_ERROR},
        {"exc": ClientError()},
        {"exc": TimeoutError()},
        {"text": "kein JSON"},
        {"json": {"driveType": "personal"}},  # keine id
        {"json": {"id": ""}},
        {"json": ["keine", "map"]},
    ],
    ids=["401", "500", "client_error", "timeout", "invalid_json", "no_id", "empty_id", "not_a_dict"],
)
async def test_drive_lookup_fails(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    drive_mock: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Token erhalten, aber Graph liefert kein Laufwerk: Abbruch ``cannot_connect``, kein Entry, kein Token im Log."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)
    aioclient_mock.post(OAUTH2_TOKEN, json=NEW_TOKEN)
    aioclient_mock.get(DRIVE_URL, **drive_mock)

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert not hass.config_entries.async_entries(DOMAIN)
    assert "new-access-token" not in caplog.text
    assert "new-refresh-token" not in caplog.text


async def test_token_request_rejected(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Microsoft lehnt den Code ab (z. B. falsches Secret): Abbruch durch den HA-Helfer, kein Graph-Aufruf."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)
    aioclient_mock.post(OAUTH2_TOKEN, status=HTTPStatus.UNAUTHORIZED, json={"error": "invalid_client"})

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "oauth_unauthorized"
    assert not any(call[1].path == "/v1.0/me/drive" for call in aioclient_mock.mock_calls)
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_user_rejects_consent(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Nutzer bricht die Zustimmung bei Microsoft ab: Abbruch ``user_rejected_authorize``."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    state = config_entry_oauth2_flow._encode_jwt(hass, {"flow_id": result["flow_id"], "redirect_uri": REDIRECT_URI})
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?error=access_denied&state={state}")
    assert resp.status == HTTPStatus.OK

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "user_rejected_authorize"


async def test_reauth(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Reauth mit demselben Konto ersetzt das Token im bestehenden Entry."""
    allowed = config_entry.data[CONF_ALLOWED_USER]
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)
    aioclient_mock.post(OAUTH2_TOKEN, json=NEW_TOKEN)
    aioclient_mock.get(DRIVE_URL, json=DRIVE_RESPONSE)

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert config_entry.data["token"]["access_token"] == "new-access-token"
    assert config_entry.data["token"]["refresh_token"] == "new-refresh-token"
    assert config_entry.unique_id == DRIVE_ID
    assert config_entry.data[CONF_ALLOWED_USER] == allowed  # bleibt beim Reauth erhalten


async def test_reauth_wrong_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Reauth mit einem anderen Microsoft-Konto: Abbruch ``wrong_account``, altes Token bleibt."""
    old_token = dict(config_entry.data["token"])
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)
    aioclient_mock.post(OAUTH2_TOKEN, json=NEW_TOKEN)
    aioclient_mock.get(DRIVE_URL, json={**DRIVE_RESPONSE, "id": "other-drive"})

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert config_entry.data["token"] == old_token


async def test_invalid_user_rejected(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mcp_user: MockUser,
) -> None:
    """Unbekannte oder systemeigene Benutzer-IDs werden nicht angenommen; das Formular erscheint erneut."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = await _start_and_authorize(hass, hass_client_no_auth, result)
    aioclient_mock.post(OAUTH2_TOKEN, json=NEW_TOKEN)
    aioclient_mock.get(DRIVE_URL, json=DRIVE_RESPONSE)
    await hass.config_entries.flow.async_configure(flow_id)

    system_user = await hass.auth.async_create_system_user("Systembenutzer")
    for invalid in ("gibt-es-nicht", system_user.id):
        # Der Selector lässt fremde Werte gar nicht zu; geprüft wird auch die eigene Validierung dahinter.
        flow = hass.config_entries.flow._progress[flow_id]
        result = await flow.async_step_allowed_user({CONF_ALLOWED_USER: invalid})
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_ALLOWED_USER: "invalid_user"}
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_ALLOWED_USER: mcp_user.id})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_flow_shows_connection_info(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Der Options-Dialog zeigt URL und Befehl (ohne Token) und ändert beim Absenden nichts."""
    await hass.config.async_update(external_url="https://ha.example.com")
    result = await hass.config_entries.options.async_init(loaded_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    url = f"https://ha.example.com/api/onedrive_mcp/{loaded_entry.entry_id}/mcp"
    assert result["description_placeholders"]["url"] == url
    command = result["description_placeholders"]["claude_code"]
    assert command.startswith(f"claude mcp add --transport http onedrive {url} ")
    assert "<LONG_LIVED_ACCESS_TOKEN>" in command
    assert "mock-access-token" not in command

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert loaded_entry.options == {}
