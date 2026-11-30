"""Config-Flow ohne hinterlegte Anwendungsanmeldedaten."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from custom_components.onedrive_mcp.const import DOMAIN


@pytest.mark.usefixtures("current_request_with_host")
async def test_missing_credentials(hass: HomeAssistant) -> None:
    """Ohne Client-ID/Secret bricht der Flow ab, statt zu Microsoft weiterzuleiten."""
    assert await async_setup_component(hass, "application_credentials", {})

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"
