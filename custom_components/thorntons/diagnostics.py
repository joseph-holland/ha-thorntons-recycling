"""Diagnostics with credentials and personal data removed."""

from __future__ import annotations

from collections import Counter
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_ACCOUNT_NUMBER, CONF_PIN
from .coordinator import ThorntonsConfigEntry

TO_REDACT = {CONF_ACCOUNT_NUMBER, CONF_PIN}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ThorntonsConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    sync = coordinator.sync
    account = coordinator.data.account if coordinator.data else None
    collections = sorted(sync.collections.values(), key=lambda c: c.lifted_at)
    return {
        "entry": {"data": async_redact_data(dict(entry.data), TO_REDACT), "options": dict(entry.options)},
        "last_update_success": coordinator.last_update_success,
        "update_interval": str(coordinator.update_interval),
        "account": None
        if account is None
        else {
            "has_balance": account.balance is not None,
            "currency": account.currency,
            "bins": list(account.bins),
            "waste_types": sorted(t.value for t in account.waste_types),
            "calendar_route": account.calendar_route,
            "next_collection_date": account.next_collection_date,
            "next_collection_type": account.next_collection_raw_type,
            "status": account.status,
        },
        "history": {
            "collections": len(collections),
            "first": collections[0].lifted_at.isoformat() if collections else None,
            "last": collections[-1].lifted_at.isoformat() if collections else None,
            "by_type": dict(Counter(c.raw_type for c in collections)),
            "unweighed": sum(1 for c in collections if c.weight_kg is None),
            "transactions": len(sync.transactions),
            "transaction_codes": dict(Counter(f"{t.type_code}:{t.description}" for t in sync.transactions.values())),
            "balance_points": len(sync.balances),
            "inferred_charges": len(coordinator.data.charges) if coordinator.data else 0,
        },
        "schedule": {
            "source": sync.schedule_source,
            "entries": len(sync.schedule),
            "by_source": dict(Counter(d.source for d in sync.schedule)),
            "first": min((d.day for d in sync.schedule), default=None),
            "last": max((d.day for d in sync.schedule), default=None),
        },
    }
