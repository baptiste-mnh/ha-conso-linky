"""Config flow and reauth."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_TOKEN
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.conso_linky.const import CONF_PRM, CURVE, DOMAIN, IP_BLOCK_URL, PENDING_KEY

from .conftest import (
    DAY,
    OTHER_PRM,
    PRM,
    TODAY,
    TOKEN,
    Call,
    build_jwt,
)

pytestmark = pytest.mark.usefixtures(
    "recorder_mock", "enable_custom_integrations", "no_pause", "sync_at_8", "clock"
)

TRANSLATIONS = Path(__file__).parent.parent / "custom_components" / "conso_linky" / "translations"


@pytest.fixture(autouse=True)
def setup_mock():
    """The flow tests do not run the sync: the entry setup is replaced."""
    with patch("custom_components.conso_linky.async_setup_entry", return_value=True) as mock:
        yield mock


async def start(hass, token):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: token})


async def test_one_prm_creates_the_entry_after_one_curve_call(hass, api):
    result = await start(hass, TOKEN)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_TOKEN: TOKEN, CONF_PRM: PRM}
    assert result["context"]["unique_id"] == PRM
    assert api.calls == [Call(CURVE, TODAY - 7 * DAY, TODAY)]
    # kept in memory for the first sync, with its dates
    assert hass.data[PENDING_KEY][PRM][:2] == (TODAY - 7 * DAY, TODAY)


async def test_several_prms_ask_which_one_then_check_only_that_one(hass, api):
    token = build_jwt([PRM, OTHER_PRM])
    result = await start(hass, token)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "prm"
    assert api.calls == []
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PRM: OTHER_PRM}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_TOKEN: token, CONF_PRM: OTHER_PRM}
    assert api.count() == 1


async def test_unreadable_token_is_invalid_token_without_any_call(hass, api):
    result = await start(hass, "not-a-token")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_token"}
    assert api.calls == []


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, "invalid_auth"), (403, "ip_blocked"), (500, "cannot_connect")],
)
async def test_api_failure_shows_its_error_and_the_form_can_be_retried(hass, api, status, error):
    api.always(CURVE, status, "nope")
    result = await start(hass, TOKEN)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    api.restore(CURVE)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: TOKEN})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("language", ["en", "fr"])
async def test_ip_blocked_error_links_the_blocking_page(hass, api, language):
    api.always(CURVE, 403)
    result = await start(hass, TOKEN)
    assert result["description_placeholders"]["ip_block_url"] == IP_BLOCK_URL
    texts = json.loads((TRANSLATIONS / f"{language}.json").read_text())
    assert "{ip_block_url}" in texts["config"]["error"]["ip_blocked"]


@pytest.mark.parametrize("subs", [[PRM], [PRM, OTHER_PRM]], ids=["one-prm", "several-prms"])
async def test_already_configured_prm_aborts_without_any_call(hass, api, subs):
    MockConfigEntry(
        domain=DOMAIN, unique_id=PRM, data={CONF_TOKEN: TOKEN, CONF_PRM: PRM}
    ).add_to_hass(hass)
    result = await start(hass, build_jwt(subs))
    if len(subs) > 1:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PRM: PRM})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert api.calls == []


async def test_reauth_with_another_meter_token_is_wrong_prm_without_any_call(hass, api):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=PRM, data={CONF_TOKEN: TOKEN, CONF_PRM: PRM})
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: build_jwt([OTHER_PRM])}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "wrong_prm"}
    assert api.calls == []
    assert entry.data[CONF_TOKEN] == TOKEN
