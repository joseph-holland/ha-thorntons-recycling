"""Config, options and reauthentication flows."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

try:  # Home Assistant 2026.10+ validates with probatio (a voluptuous drop-in)
    import probatio as vol
except ImportError:  # pragma: no cover - older Home Assistant
    import voluptuous as vol  # type: ignore[no-redef]

from .api import ThorntonsApiError, ThorntonsAuthError, ThorntonsClient, ThorntonsConnectionError
from .const import (
    CONF_ACCOUNT_NUMBER,
    CONF_DAY_SWITCH,
    CONF_IMPORT_STATISTICS,
    CONF_LOW_BALANCE,
    CONF_PIN,
    CONF_SCAN_INTERVAL,
    DEFAULT_DAY_SWITCH,
    DEFAULT_LOW_BALANCE,
    DEFAULT_SCAN_HOURS,
    DOMAIN,
    MAX_SCAN_HOURS,
    MIN_SCAN_HOURS,
)
from .models import account_key, mask_account

_LOGGER = logging.getLogger(__name__)

PIN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


async def _validate(hass, account: str, pin: str) -> dict[str, str]:
    """Return form errors (empty if the credentials work)."""
    client = ThorntonsClient(async_get_clientsession(hass), account, pin)
    try:
        await client.async_get_account()
    except ThorntonsAuthError:
        return {"base": "invalid_auth"}
    except ThorntonsConnectionError:
        return {"base": "cannot_connect"}
    except ThorntonsApiError:
        return {"base": "unknown"}
    except Exception:
        _LOGGER.exception("Unexpected error validating Thorntons account")
        return {"base": "unknown"}
    return {}


class ThorntonsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a Thorntons account."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            account = user_input[CONF_ACCOUNT_NUMBER].strip()
            pin = user_input[CONF_PIN].strip()
            await self.async_set_unique_id(account_key(account))
            self._abort_if_unique_id_configured()
            errors = await _validate(self.hass, account, pin)
            if not errors:
                return self.async_create_entry(
                    title=self._title(account),
                    data={CONF_ACCOUNT_NUMBER: account, CONF_PIN: pin},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ACCOUNT_NUMBER): TextSelector(),
                    vol.Required(CONF_PIN): PIN_SELECTOR,
                }
            ),
            errors=errors,
        )

    def _title(self, account: str) -> str:
        """'Thorntons Recycling', plus a masked account suffix for second and later accounts."""
        if self._async_current_entries(include_ignore=False):
            return f"Thorntons Recycling {mask_account(account)}"
        return "Thorntons Recycling"

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = user_input[CONF_PIN].strip()
            errors = await _validate(self.hass, entry.data[CONF_ACCOUNT_NUMBER], pin)
            if not errors:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_PIN: pin})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PIN): PIN_SELECTOR}),
            description_placeholders={"account": mask_account(entry.data[CONF_ACCOUNT_NUMBER])},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> ThorntonsOptionsFlow:
        return ThorntonsOptionsFlow()


class ThorntonsOptionsFlow(OptionsFlow):
    """Polling interval, low-balance threshold and statistics import."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            return self.async_create_entry(data=user_input)
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_HOURS)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_HOURS,
                            max=MAX_SCAN_HOURS,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="h",
                        )
                    ),
                    vol.Required(
                        CONF_LOW_BALANCE, default=options.get(CONF_LOW_BALANCE, DEFAULT_LOW_BALANCE)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=0, max=500, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="€"
                        )
                    ),
                    vol.Required(
                        CONF_DAY_SWITCH, default=options.get(CONF_DAY_SWITCH, DEFAULT_DAY_SWITCH)
                    ): TimeSelector(),
                    vol.Required(
                        CONF_IMPORT_STATISTICS, default=options.get(CONF_IMPORT_STATISTICS, True)
                    ): BooleanSelector(),
                }
            ),
        )
