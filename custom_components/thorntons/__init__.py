"""The Thorntons Recycling integration."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

try:  # Home Assistant 2026.10+ validates with probatio (a voluptuous drop-in)
    import probatio as vol
except ImportError:  # pragma: no cover - older Home Assistant
    import voluptuous as vol  # type: ignore[no-redef]

from .api import ThorntonsClient
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_PATH,
    CONF_ACCOUNT_NUMBER,
    CONF_PIN,
    DOMAIN,
    SERVICE_CLEAR_CALENDAR,
    SERVICE_IMPORT_CALENDAR,
    SERVICE_REFRESH,
)
from .coordinator import ThorntonsConfigEntry, ThorntonsCoordinator
from .pdf_calendar import PdfCalendarError, parse_calendar_pdf

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

ENTRY_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})
IMPORT_SCHEMA = ENTRY_SCHEMA.extend({vol.Required(ATTR_PATH): cv.string})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's services."""

    def _coordinators(call: ServiceCall) -> list[ThorntonsCoordinator]:
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        entries = [
            e for e in hass.config_entries.async_loaded_entries(DOMAIN) if entry_id is None or e.entry_id == entry_id
        ]
        if not entries:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_entry")
        return [e.runtime_data for e in entries]

    async def refresh(call: ServiceCall) -> None:
        for coordinator in _coordinators(call):
            await coordinator.async_request_refresh()

    async def import_calendar(call: ServiceCall) -> dict:
        path = Path(call.data[ATTR_PATH])
        if not path.is_absolute():
            path = Path(hass.config.path(str(path)))
        if not hass.config.is_allowed_path(str(path)):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="path_not_allowed",
                translation_placeholders={"path": str(path)},
            )
        coordinators = _coordinators(call)
        try:
            data = await hass.async_add_executor_job(path.read_bytes)
            result = await hass.async_add_executor_job(parse_calendar_pdf, data)
        except FileNotFoundError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="file_not_found",
                translation_placeholders={"path": str(path)},
            ) from err
        except PdfCalendarError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pdf_parse_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        for coordinator in coordinators:
            await coordinator.async_set_schedule(result.days, f"pdf:{path.name}")
        for warning in result.warnings:
            _LOGGER.warning("Calendar PDF %s: %s", path.name, warning)
        return {
            "collections": len(result.days),
            "first": result.first_day.isoformat() if result.first_day else None,
            "last": result.last_day.isoformat() if result.last_day else None,
            "legend": {colour: wt.value for colour, wt in result.legend.items()},
            "warnings": result.warnings,
        }

    async def clear_calendar(call: ServiceCall) -> None:
        for coordinator in _coordinators(call):
            await coordinator.async_clear_schedule()

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, refresh, schema=ENTRY_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_CALENDAR,
        import_calendar,
        schema=IMPORT_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_CLEAR_CALENDAR, clear_calendar, schema=ENTRY_SCHEMA)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> bool:
    """Set up one Thorntons account."""
    client = ThorntonsClient(
        async_get_clientsession(hass),
        entry.data[CONF_ACCOUNT_NUMBER],
        entry.data[CONF_PIN],
    )
    coordinator = ThorntonsCoordinator(hass, entry, client)
    await coordinator.async_load_cache()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> None:
    """Delete the cached history when the account is removed.

    Imported long-term statistics are left in place, so graphs of past
    collections survive a remove and re-add.
    """
    from .models import account_key
    from .storage import ThorntonsStore

    await ThorntonsStore(hass, account_key(entry.data[CONF_ACCOUNT_NUMBER])).async_remove()
