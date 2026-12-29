"""Config flow for North Georgia EMC."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
import aiohttp

from homeassistant.helpers.aiohttp_client import async_create_clientsession
import homeassistant.helpers.config_validation as cv

from .api import NgemcApiError, NgemcAuthError, NgemcClient
from .const import (
    CONF_MONTHLY_FEE,
    DEFAULT_MONTHLY_FEE,
    CONF_ACCOUNT,
    CONF_KEYMBR,
    CONF_PRICE,
    DEFAULT_PRICE,
    CONF_METER,
    CONF_PASSWORD,
    CONF_SERVICE_ADDRESS,
    CONF_USERNAME,
    DOMAIN,
    NAME,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): cv.string,
        vol.Required(CONF_PASSWORD): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
    }
)


class NgemcConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the NGEMC config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._reauth_entry = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return NgemcOptionsFlow()

    async def _validate(self, username: str, password: str) -> dict[str, Any]:
        """Log in and return the config-entry data, or raise."""
        session = async_create_clientsession(
            self.hass, auto_cleanup=False, cookie_jar=aiohttp.CookieJar()
        )
        try:
            client = NgemcClient(session, username, password)
            await client.async_login()
            info = await client.async_get_account_info()
        finally:
            await session.close()
        return {
            CONF_USERNAME: username,
            CONF_PASSWORD: password,
            CONF_ACCOUNT: info.member_sep,
            CONF_KEYMBR: info.keymbr,
            CONF_METER: info.meter,
            CONF_SERVICE_ADDRESS: info.service_address,
        }

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                data = await self._validate(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except NgemcAuthError:
                errors["base"] = "invalid_auth"
            except NgemcApiError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error validating NGEMC login")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(data[CONF_ACCOUNT])
                self._abort_if_unique_id_configured()
                title = NAME
                if data.get(CONF_SERVICE_ADDRESS):
                    title = f"{NAME} ({data[CONF_SERVICE_ADDRESS]})"
                return self.async_create_entry(title=title, data=data)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        assert self._reauth_entry is not None
        if user_input is not None:
            try:
                data = await self._validate(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except NgemcAuthError:
                errors["base"] = "invalid_auth"
            except NgemcApiError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during NGEMC reauth")
                errors["base"] = "unknown"
            else:
                self.hass.config_entries.async_update_entry(
                    self._reauth_entry, data={**self._reauth_entry.data, **data}
                )
                await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
        )


class NgemcOptionsFlow(OptionsFlow):
    """Options: the price used for the Energy dashboard cost statistic."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        current = self.config_entry.options.get(CONF_PRICE, DEFAULT_PRICE)
        fee = self.config_entry.options.get(CONF_MONTHLY_FEE, DEFAULT_MONTHLY_FEE)
        schema = vol.Schema(
            {
                vol.Required(CONF_PRICE, default=current): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=2,
                        step="any",
                        mode=selector.NumberSelectorMode.BOX,
                        unit_of_measurement=f"{self.hass.config.currency}/kWh",
                    )
                ),
                vol.Required(CONF_MONTHLY_FEE, default=fee): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=500,
                        step="any",
                        mode=selector.NumberSelectorMode.BOX,
                        unit_of_measurement=self.hass.config.currency,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
