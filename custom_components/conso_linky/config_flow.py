"""Config flow for Conso Linky."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_TOKEN
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import dt as dt_util

from .api import (
    ConsoAuthError,
    ConsoBlockedError,
    ConsoClient,
    ConsoError,
    ConsoNoDataError,
    prms_from_token,
)
from .const import (
    CONF_PRM,
    CONSO_URL,
    CURVE,
    DOMAIN,
    IP_BLOCK_URL,
    PENDING_KEY,
    USER_AGENT,
)
from .stats import PARIS

TOKEN_SCHEMA = vol.Schema(
    {vol.Required(CONF_TOKEN): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))}
)
PLACEHOLDERS = {"conso_url": CONSO_URL, "ip_block_url": IP_BLOCK_URL}


class ConsoLinkyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the token, pick the PRM, and check them with one API call."""

    VERSION = 1

    def __init__(self) -> None:
        self._token = ""
        self._prms: list[str] = []

    async def _async_check(self, token: str, prm: str) -> str | None:
        """Fetch the last 7 days. Return an error key, or None and keep the response."""
        today = dt_util.now(PARIS).date()
        start = today - timedelta(days=7)
        client = ConsoClient(async_get_clientsession(self.hass), token, prm, USER_AGENT)
        try:
            points = await client.fetch(CURVE, start, today)
        except ConsoNoDataError:
            points = []
        except ConsoAuthError:
            return "invalid_auth"
        except ConsoBlockedError:
            return "ip_blocked"
        except ConsoError:
            return "cannot_connect"
        self.hass.data.setdefault(PENDING_KEY, {})[prm] = (start, today, points)
        return None

    async def _async_check_new(self, prm: str) -> str | None:
        await self.async_set_unique_id(prm)
        self._abort_if_unique_id_configured()
        return await self._async_check(self._token, prm)

    def _create_entry(self, prm: str) -> ConfigFlowResult:
        return self.async_create_entry(
            title=f"Linky {prm}", data={CONF_TOKEN: self._token, CONF_PRM: prm}
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._token = user_input[CONF_TOKEN].strip()
            self._prms = prms_from_token(self._token)
            if not self._prms:
                errors["base"] = "invalid_token"
            elif len(self._prms) > 1:
                return await self.async_step_prm()
            elif error := await self._async_check_new(self._prms[0]):
                errors["base"] = error
            else:
                return self._create_entry(self._prms[0])
        return self.async_show_form(
            step_id="user",
            data_schema=TOKEN_SCHEMA,
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )

    async def async_step_prm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            prm = user_input[CONF_PRM]
            if error := await self._async_check_new(prm):
                errors["base"] = error
            else:
                return self._create_entry(prm)
        schema = vol.Schema(
            {
                vol.Required(CONF_PRM): SelectSelector(
                    SelectSelectorConfig(options=self._prms, mode=SelectSelectorMode.DROPDOWN)
                )
            }
        )
        return self.async_show_form(
            step_id="prm",
            data_schema=schema,
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            prms = prms_from_token(token)
            if not prms:
                errors["base"] = "invalid_token"
            elif entry.data[CONF_PRM] not in prms:
                errors["base"] = "wrong_prm"
            elif error := await self._async_check(token, entry.data[CONF_PRM]):
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_TOKEN: token})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=TOKEN_SCHEMA,
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )
