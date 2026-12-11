"""Constants for the Thorntons Recycling integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "thorntons"
MANUFACTURER: Final = "Thorntons Recycling"

CONF_ACCOUNT_NUMBER: Final = "account_number"
CONF_PIN: Final = "pin"
CONF_SCAN_INTERVAL: Final = "scan_interval_hours"
CONF_LOW_BALANCE: Final = "low_balance_threshold"
CONF_IMPORT_STATISTICS: Final = "import_statistics"

DEFAULT_SCAN_HOURS: Final = 6
MIN_SCAN_HOURS: Final = 1
MAX_SCAN_HOURS: Final = 24
DEFAULT_LOW_BALANCE: Final = 15.0

# Exponential backoff after failures, capped so we never go quiet for long.
BACKOFF_BASE: Final = timedelta(minutes=15)
BACKOFF_MAX: Final = timedelta(hours=6)

STORAGE_VERSION: Final = 1
# Balance readings younger than this are re-reconciled against the payment
# history on every refresh; older intervals are finalised into the charge
# ledger (the payment history only covers about 12 months).
CHARGE_FINALISE_AFTER: Final = timedelta(days=35)
# A fetched lift history this much smaller than the cache is treated as a
# glitch rather than as deletions.
HISTORY_SHRINK_LIMIT: Final = 0.8

CONF_DAY_SWITCH: Final = "day_switch_time"
DEFAULT_DAY_SWITCH: Final = "10:00:00"
CONF_ALLOW_PARTIAL: Final = "allow_partial"

# Limits for calendar PDFs (a real one is about 100 KB, one page).
PDF_MAX_BYTES: Final = 5_000_000
PDF_MAX_PAGES: Final = 12
PDF_MAX_OPERATIONS: Final = 200_000

PAY_URL: Final = "https://thorntonsrecycling.wis.ie/customer/paybills"
PORTAL_URL: Final = "https://thorntonsrecycling.wis.ie/customer/collections"
CALENDAR_PDF_URL: Final = "https://thorntonsrecycling.wis.ie/customer/collections/getcalendar"

SERVICE_REFRESH: Final = "refresh"
SERVICE_IMPORT_CALENDAR: Final = "import_calendar_pdf"
SERVICE_CLEAR_CALENDAR: Final = "clear_calendar"
ATTR_PATH: Final = "path"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"

EVENT_NEW_COLLECTION: Final = "thorntons_new_collection"
