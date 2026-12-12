# Thorntons Recycling for Home Assistant

A Home Assistant integration for [Thorntons Recycling](https://www.thorntonsrecycling.ie/)
household customers in Ireland. It shows your bin collection days, every
weighed bin lift back to when your account started, your balance and
your top-ups, using the same account number and PIN as the Thorntons app.

Unofficial: not affiliated with or endorsed by Thorntons Recycling.

![Bin weights per month and per year, imported into Home Assistant's long-term statistics](https://raw.githubusercontent.com/joseph-holland/ha-thorntons-recycling/main/docs/images/weights.png)

## What you get

* **Calendars**: one for all collections and one per bin, as all-day events.
* **Collection sensors**: next collection (date, type, days until), next
  date and days until for each bin, and "collection today / tomorrow"
  binary sensors, overall and per bin.
* **Weights**, for each bin and all bins combined: this week, this month,
  last month, this year, last year, rolling 30/90/365 days, all time, number
  of lifts, average lift, last lift weight and time.
* **Recycling rate**: share of weight recycled or composted, this year and
  over 365 days.
* **Money**: balance, low-balance warning (threshold in options), last
  top-up and its date, top-ups this month and this year, and charges
  (see [Limitations](#limitations)).
* **Long-term statistics backfill.** Your whole lift history is imported
  into Home Assistant's statistics on first set-up, so the energy-style
  monthly and yearly bar charts show collections from before you
  installed the integration. Re-imports are idempotent, and corrected or
  removed lifts are reconciled. Removing the account removes its
  statistics too; they're rebuilt from Thorntons' history if you add it
  back (top-ups only go back about a year).
* **Calendar PDF import** to load the official annual calendar, including
  Christmas and bank-holiday changes.
* An example dashboard, example automations and blueprints for reminders,
  low balance, heavy bins, monthly summaries and connection problems.

## Installation

### HACS

1. HACS → ⋮ → Custom repositories → add this repository's URL as an
   *Integration*.
2. Install **Thorntons Recycling** and restart Home Assistant.

### Manual

Copy `custom_components/thorntons` into your `config/custom_components`
folder and restart Home Assistant.

## Set-up

Settings → Devices & services → Add integration → **Thorntons Recycling**,
then enter the account number and PIN you use in the Thorntons app. You
can add more than one account.

Options (⚙ on the integration): refresh interval (1–24 hours, default 6),
the low-balance threshold, the **day-switch time** (default 10:00: until
then, today's collection still shows as "next", like trash-card and
Waste Collection Schedule do), and whether to import long-term statistics.

### Load your collection calendar

The Thorntons app API only reports your *next* collection, so load the
full year from the calendar PDF:

1. Sign in at [thorntonsrecycling.wis.ie](https://thorntonsrecycling.wis.ie/customer/collections)
   and download your collection calendar PDF.
2. Copy it to Home Assistant, for example to `/media/thorntons-calendar.pdf`
   (the folder must be in `media_dirs` or `allowlist_external_dirs`; avoid
   `/config/www`, which is served publicly).
3. Developer tools → Actions → **Thorntons Recycling: Import calendar PDF**
   with `path: /media/thorntons-calendar.pdf`. If you have more than one
   Thorntons account, also choose the account (`config_entry_id`): each
   calendar belongs to one collection route.

The response lists how many collections were found and any warnings.
If the PDF looks incomplete (a month missing days, colours the parser
can't read), the import is refused and your existing calendar is kept;
set `allow_partial: true` to import it anyway. Repeat when the new
calendar comes out each November. The parser reads the PDF's coloured day
cells and its colour legend; it doesn't use OCR or any online service.

Within the months the PDF covers, it's authoritative. Outside them (or
before you import one), the next collection reported by the Thorntons app
is used. If Thorntons is unreachable, the imported calendar and cached
history keep working; only the balance goes unavailable.

## Dashboard

`examples/dashboard.yaml` is a sections dashboard: upcoming bins with
colours, a month calendar, balance with a **Top up account** button that
opens the official payment page, monthly and yearly weight and spending
charts, recent lifts and the integration's status. Its charts use the
imported statistics, whose ids contain a short per-account key. Generate a
version for your account with:

```sh
python scripts/build_dashboard.py thorntons_recycling <key> > dashboard.json
```

where `<key>` is the 10-character id in Developer tools → Statistics
(search `thorntons:`). Paste the result into a new dashboard's raw
configuration editor.

## Automations and blueprints

* `blueprints/automation/thorntons/`: collection reminder (evening before or
  morning of), low balance, unusually heavy bin, monthly summary and
  connection problem. Import them from Settings → Automations →
  Blueprints.
* `examples/automations.yaml`: the same as plain YAML.

The integration fires a `thorntons_new_collection` event for each new
lift it sees, with `config_entry_id`, `waste_type`, `bin`, `weight_kg` and
`lifted_at`.

Calendar events are titled plainly ("General waste", "Recycling",
"Compost") so cards such as [trash-card](https://github.com/idaho/hassio-trash-card)
can match them. The per-bin "next collection" sensors are date sensors
with `days_until` (and `daysTo`) attributes.

New bin types (say, glass) that appear in the history or an imported
calendar are picked up automatically: the integration reloads to add
their entities.

## Actions

| Action | What it does |
|---|---|
| `thorntons.refresh` | Fetch from Thorntons now |
| `thorntons.import_calendar_pdf` | Load collection days from a calendar PDF |
| `thorntons.clear_calendar` | Remove collection days loaded from a PDF |

## Limitations

The integration uses the Thorntons mobile app's API. Details are in
[docs/api.md](docs/api.md).

* **Charges** per lift, pricing plans and weight allowances aren't
  available from that API. The integration works out charges from balance
  changes it sees (balance before + top-ups − balance after), starting
  from when you install it, and recomputes them from all the readings it
  has kept on every refresh, so a top-up that shows up late doesn't leave
  a phantom charge. A charge is dated when the integration saw it, which
  can be a refresh after it happened. "Charges this month" and "this
  year" show what has been seen so far, with a `complete: false`
  attribute and `counting_since` until a whole period has been tracked;
  "Charges last month" is unavailable only if tracking hadn't started
  during that month. Charges aren't split by bin.
* **Top-ups** history covers roughly the last 12 months.
* The **calendar** comes from the PDF; the app API's calendar endpoint
  returns errors.
* The customer website's statistics and transaction pages need a login
  with a CAPTCHA, so the integration doesn't use them.

## Privacy and security

* Your account number and PIN are stored in Home Assistant's config entry
  and sent only to Thorntons over HTTPS, with certificate checks.
* Your name, address, email and phone number are dropped as soon as the
  API response is read: they never reach entities, storage, logs or
  diagnostics.
* Entity, device and statistic ids use a hash of the account number, so
  the number doesn't appear in them. Account numbers are short, so treat
  this as pseudonymous rather than anonymous. Diagnostics are redacted.
* The integration is read-only. **Top up account** just opens Thorntons'
  own payment page; the integration never handles card details or
  payments.

## Development

```sh
uv venv -p 3.14 && uv pip install pytest-homeassistant-custom-component pypdf ruff mypy
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
```

`api.py`, `models.py`, `analytics.py` and `pdf_calendar.py` don't import
Home Assistant, so the client can become a standalone package. Test
fixtures are synthetic.

## Licence

MIT. Uses [pypdf](https://github.com/py-pdf/pypdf) (BSD-3-Clause).
