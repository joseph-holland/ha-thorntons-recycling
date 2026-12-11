"""Build the example dashboard.

Usage: python scripts/build_dashboard.py [ENTITY_PREFIX] [STATISTIC_KEY] > dashboard.json

ENTITY_PREFIX defaults to "thorntons_recycling" (the entity id prefix of a
single configured account). STATISTIC_KEY is the 10-character id in the
account's statistic ids (Developer tools > Statistics, search "thorntons:").
"""

from __future__ import annotations

import json
import sys

PREFIX = sys.argv[1] if len(sys.argv) > 1 else "thorntons_recycling"
KEY = sys.argv[2] if len(sys.argv) > 2 else "ACCOUNT_KEY"
PAY_URL = "https://thorntonsrecycling.wis.ie/customer/paybills"


def s(name: str) -> str:
    return f"sensor.{PREFIX}_{name}"


def b(name: str) -> str:
    return f"binary_sensor.{PREFIX}_{name}"


def stat(name: str) -> str:
    return f"thorntons:{KEY}_{name}"


BINS = [
    ("general_waste", "General waste", "⚫", "grey", "mdi:trash-can"),
    ("recycling", "Recycling", "🟢", "green", "mdi:recycle"),
    ("compost", "Compost", "🟤", "brown", "mdi:sprout"),
]

NEXT_MD = (
    "{% set p = '" + f"sensor.{PREFIX}_" + "' %}\n"
    "{% set bins = [('general_waste','⚫','General waste'),('recycling','🟢','Recycling'),"
    "('compost','🟤','Compost')] %}\n"
    "{% set n = states(p ~ 'days_until_next_collection') %}\n"
    "### {% if n == '0' %}Bins today{% elif n == '1' %}Bins tomorrow{% elif n | is_number %}Next bins in {{ n }} days"
    "{% else %}No collection scheduled{% endif %}\n"
    "| | Bin | Next | |\n|---|---|---|---|\n"
    "{% for key, icon, label in bins %}{% set d = states(p ~ 'next_' ~ key ~ '_collection') %}"
    "{% set days = states(p ~ 'days_until_' ~ key ~ '_collection') %}"
    "{% if d not in ['unknown','unavailable'] %}| {{ icon }} | {{ label }} | "
    "{{ as_datetime(d).strftime('%a %-d %b') }} | {{ 'today' if days == '0' else 'tomorrow' if days == '1' "
    "else 'in ' ~ days ~ ' days' }} |\n{% endif %}{% endfor %}"
)

SPLIT_MD = (
    "{% set p = '" + f"sensor.{PREFIX}_" + "' %}"
    "**{{ states(p ~ 'recycled_or_composted_this_year') }}%** of your bin weight was recycled or composted "
    "this year ({{ states(p ~ 'recycled_or_composted_365_days') }}% over the last 365 days).\n\n"
    "This year: ⚫ {{ states(p ~ 'general_waste_weight_this_year') | float(0) | round(0) }} kg · "
    "🟢 {{ states(p ~ 'recycling_weight_this_year') | float(0) | round(0) }} kg · "
    "🟤 {{ states(p ~ 'compost_weight_this_year') | float(0) | round(0) }} kg"
)


def tile(entity: str, name: str | None = None, **extra) -> dict:
    card = {"type": "tile", "entity": entity, **extra}
    if name:
        card["name"] = name
    return card


def stats_graph(title: str, ids: list[tuple[str, str]], period: str, days: int) -> dict:
    return {
        "type": "statistics-graph",
        "title": title,
        "entities": [{"entity": i, "name": n} for i, n in ids],
        "period": period,
        "days_to_show": days,
        "chart_type": "bar",
        "stat_types": ["change"],
        "hide_legend": False,
    }


weights = [
    (stat("general_weight"), "General waste"),
    (stat("recycling_weight"), "Recycling"),
    (stat("organic_weight"), "Compost"),
]

view = {
    "title": "Waste",
    "path": "waste",
    "type": "sections",
    "max_columns": 3,
    "sections": [
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Bin days", "icon": "mdi:calendar"},
                {"type": "markdown", "content": NEXT_MD},
                *[
                    tile(s(f"next_{key}_collection"), label, icon=icon, color=colour)
                    for key, label, _, colour, icon in BINS
                ],
                {"type": "calendar", "entities": [f"calendar.{PREFIX}_collections"], "initial_view": "dayGridMonth"},
            ],
        },
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Account", "icon": "mdi:wallet"},
                tile(s("balance"), "Balance", color="primary"),
                {
                    "type": "button",
                    "name": "Top up account",
                    "icon": "mdi:credit-card-plus",
                    "tap_action": {"action": "url", "url_path": PAY_URL},
                    "grid_options": {"columns": 6, "rows": 1},
                    "show_state": False,
                },
                tile(b("low_balance"), "Low balance"),
                tile(s("last_top_up"), "Last top-up"),
                tile(s("top_ups_this_year"), "Top-ups this year"),
                tile(s("charges_this_month"), "Charges this month"),
                stats_graph("Top-ups per month", [(stat("top_ups"), "Top-ups")], "month", 365),
                stats_graph("Spending per year", [(stat("top_ups"), "Top-ups")], "year", 1825),
            ],
        },
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Weights", "icon": "mdi:weight-kilogram"},
                stats_graph("Kg collected per month", weights, "month", 365),
                stats_graph("Kg collected per year", weights, "year", 1825),
                {"type": "markdown", "content": SPLIT_MD},
            ],
        },
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Recent collections", "icon": "mdi:history"},
                *[
                    card
                    for key, label, _, colour, icon in BINS
                    for card in (
                        tile(s(f"{key}_last_collected"), f"{label} last lifted", icon=icon, color=colour),
                        tile(s(f"{key}_last_weight"), f"{label} weight", icon="mdi:weight-kilogram", color=colour),
                    )
                ],
                tile(s("all_bins_weight_this_month"), "This month", icon="mdi:weight-kilogram"),
                tile(s("all_bins_weight_last_month"), "Last month", icon="mdi:weight-kilogram"),
            ],
        },
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Status", "icon": "mdi:information-outline"},
                tile(b("thorntons_connection"), "Thorntons connection"),
                tile(s("last_refresh"), "Last refresh"),
                tile(s("calendar_source"), "Calendar"),
                tile(f"button.{PREFIX}_refresh", "Refresh now"),
            ],
        },
    ],
}

json.dump({"title": "Waste", "views": [view]}, sys.stdout, indent=1, ensure_ascii=False)
