"""The Thorntons Recycling integration."""

from __future__ import annotations

from datetime import time
import logging
from pathlib import Path

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from . import statistics as stats
from .api import ThorntonsClient
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_PATH,
    CONF_ACCOUNT_NUMBER,
    CONF_ALLOW_PARTIAL,
    CONF_DAY_SWITCH,
    CONF_PIN,
    DEFAULT_DAY_SWITCH,
    DOMAIN,
    SERVICE_CLEAR_CALENDAR,
    SERVICE_IMPORT_CALENDAR,
    SERVICE_REFRESH,
)
from .coordinator import ThorntonsConfigEntry, ThorntonsCoordinator
from .models import account_key
from .pdf_calendar import CalendarParseResult, PdfCalendarError, parse_calendar_pdf
from .storage import ThorntonsStore

try:  # Home Assistant 2026.10+ validates with probatio (a voluptuous drop-in)
    import probatio as vol
except ImportError:  # pragma: no cover - older Home Assistant
    import voluptuous as vol  # type: ignore[no-redef]

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

ENTRY_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})
IMPORT_SCHEMA = ENTRY_SCHEMA.extend(
    {vol.Required(ATTR_PATH): cv.string, vol.Optional(CONF_ALLOW_PARTIAL, default=False): cv.boolean}
)


def _read_allowed(hass: HomeAssistant, path: Path) -> bytes | None:
    """Check the allowlist and read the file (blocking: run in the executor)."""
    if not hass.config.is_allowed_path(str(path)):
        return None
    return path.read_bytes()


def _load_pdf(hass: HomeAssistant, path: Path) -> tuple[bytes, CalendarParseResult] | None:
    data = _read_allowed(hass, path)
    if data is None:
        return None
    return data, parse_calendar_pdf(data)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions."""

    def _coordinators(call: ServiceCall, *, single: bool = False) -> list[ThorntonsCoordinator]:
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        loaded = hass.config_entries.async_loaded_entries(DOMAIN)
        if single and entry_id is None and len(loaded) > 1:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="choose_account")
        entries = [e for e in loaded if entry_id is None or e.entry_id == entry_id]
        if not entries:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_entry")
        return [e.runtime_data for e in entries]

    async def refresh(call: ServiceCall) -> None:
        for coordinator in _coordinators(call):
            await coordinator.async_request_refresh()

    async def import_calendar(call: ServiceCall) -> dict:
        # A calendar belongs to one collection route, so with several
        # accounts the caller must say which one it's for.
        coordinators = _coordinators(call, single=True)
        path = Path(call.data[ATTR_PATH])
        if not path.is_absolute():
            path = Path(hass.config.path(str(path)))
        try:
            loaded = await hass.async_add_executor_job(_load_pdf, hass, path)
        except (FileNotFoundError, IsADirectoryError) as err:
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
        if loaded is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="path_not_allowed",
                translation_placeholders={"path": str(path)},
            )
        _, result = loaded
        if result.problems and not call.data[CONF_ALLOW_PARTIAL]:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pdf_incomplete",
                translation_placeholders={"problems": "; ".join(result.problems)},
            )
        for coordinator in coordinators:
            await coordinator.async_set_schedule(result.days, result.coverage, f"pdf:{path.name}")
        for warning in [*result.warnings, *result.problems]:
            _LOGGER.warning("Calendar PDF %s: %s", path.name, warning)
        return {
            "collections": len(result.days),
            "first": result.first_day.isoformat() if result.first_day else None,
            "last": result.last_day.isoformat() if result.last_day else None,
            "legend": {colour: wt.value for colour, wt in result.legend.items()},
            "warnings": result.warnings,
            "problems": result.problems,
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
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # Thorntons is down, but the calendar and history are cached: start
        # with those so reminders keep working, and keep retrying.
        if not coordinator.has_cache:
            raise
        _LOGGER.warning("Thorntons is unavailable; starting from cached data")
        coordinator.async_use_cache()
    entry.runtime_data = coordinator

    # Entities are created per waste stream at setup; reload if a new stream
    # (e.g. glass) turns up in the history or an imported calendar.
    known = set(coordinator.data.waste_types)

    @callback
    def _check_new_streams() -> None:
        if coordinator.data and not coordinator.data.waste_types <= known:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(coordinator.async_add_listener(_check_new_streams))

    # Day-relative values ("days until", "tomorrow", "next") change at local
    # midnight and at the day-switch time even when nothing was fetched.
    @callback
    def _tick(_now) -> None:
        coordinator.async_update_listeners()

    switch = dt_util.parse_time(entry.options.get(CONF_DAY_SWITCH, DEFAULT_DAY_SWITCH)) or time(10)
    entry.async_on_unload(async_track_time_change(hass, _tick, hour=0, minute=0, second=5))
    entry.async_on_unload(
        async_track_time_change(hass, _tick, hour=switch.hour, minute=switch.minute, second=switch.second)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> None:
    """Delete the cache and imported statistics when the account is removed.

    Statistics are rebuilt from the provider's full history if the account
    is added again; leaving them would let a shorter payment history rebase
    the old cumulative sums.
    """
    key = account_key(entry.data[CONF_ACCOUNT_NUMBER])
    await ThorntonsStore(hass, key).async_remove()
    if "recorder" in hass.config.components:
        await stats.async_clear(hass, key)
