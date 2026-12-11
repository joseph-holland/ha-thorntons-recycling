# Thorntons mobile API (verified behaviour)

The API the official Thorntons Recycling mobile app uses, verified against a
live household account on 11 December 2026. All values below are synthetic.

Base URL: `https://thorntons.puca.com/thorntons/`

Every request is a `POST` with a JSON body and is authenticated by the
account number and PIN in that body. There's no session, token or cookie,
and no CAPTCHA. The server is a Spring Boot application: unknown paths
return a Spring-style `404` body (`timestamp`, `status`, `error`, `path`).

## Errors

| Situation | HTTP | Body |
|---|---|---|
| Wrong account number or PIN | 401 | `{"error": "VALIDATION_ERROR", "description": "The user credentials are invalid. …"}` |
| Server-side failure | 500 | `{"error": "INTERNAL_ERROR", "description": "Sorry, something unexpected happened. …"}` |
| Unknown path | 404 | `{"timestamp": "…", "status": 404, "error": "Not Found", "path": "…"}` |

The client also treats an `error` field on an HTTP 200 response as a failure.

## `POST api/login`: not available

Returns `404 Not Found`. `api/customer/validate` serves as the login.

## `POST api/customer/validate`

Request: `{"accountNumber": "123456", "pin": "9999"}`

Response (personal fields shown with their types only; the integration
discards them at parse time):

| Field | Type | Example / notes |
|---|---|---|
| `statusCode` | int | `200` |
| `accountNumber`, `pin` | string | echoed back: never logged |
| `firstname`, `surname`, `fullname`, `email`, `mobile`, `telephone` | string/null | personal: discarded |
| `houseNumber`, `addressLine1`–`addressLine6`, `addressArea`, `townland` | string/null | personal: discarded |
| `accountContact`, `marketingContact` | bool | discarded |
| `brownBin` | bool | `true` if the household has a compost bin |
| `bins` | string | comma-separated, e.g. `"240L Waste, 240L Recycling, 140L Compost, 240L Recycling"` (two recycling bins appear twice) |
| `calendar` | string | collection route, e.g. `"Exampletown A"` |
| `wasteArea` | string/null | null on the test account |
| `currentBalance` | float | `42.5` |
| `currency` | string | `"EUR"` |
| `nextCollectionDate` | string | ISO date, e.g. `"2026-12-15"`; equals today on a collection day |
| `nextCollectionWasteType` | string | `"Waste"`, `"Recycling"` or `"Compost"` |
| `status` | string | `"2"` on an active account; meaning otherwise unknown |

## `POST api/customer/getbincollection`

Request: `{"accountNumber": "…", "pin": "…", "maxNumberTransactions": 100, "priorToDate": 0}`

```json
{"collections": [
  {"liftDate": 1796746291000, "liftWeight": 12.0, "type": "240L Recycling", "vehicle_no": "TEST1"}
]}
```

* `liftDate` is **milliseconds** since the Unix epoch (UTC).
* `liftWeight` is kilograms. Some lifts are recorded as `0.0`.
* `type` is the bin description (`"<size>L Waste|Recycling|Compost"`).
* Rows are newest first.
* **Pagination isn't needed**: the endpoint returned the account's whole
  history (195 lifts back to November 2021) with `maxNumberTransactions`
  set to 5 or 100, and ignored `priorToDate` (`0`, the oldest lift's
  timestamp in ms, and in seconds all gave the same result).
* Two lifts can share the same `liftDate` and `type` when a household has
  two bins of that type, so the timestamp alone isn't a unique key. The
  integration keys lifts on timestamp, type and their order within that
  timestamp.

## `POST api/customer/getpaymenthistory`

Same request shape as collections.

```json
{"transactions": [
  {"amount": 50.0, "timestamp": 1796121000000, "type": "Visa Card", "type_code": "5", "type_description": "Front End Bill Payment"}
]}
```

* `timestamp` is milliseconds since the epoch.
* Only **payments into the account** are returned (all positive amounts).
  No lift charges, subscriptions or refunds appeared on the test account.
* `type_code` `"5"` / `"Front End Bill Payment"` is a card top-up made in
  the app or on the website. Other codes are classified from their
  description and otherwise reported as "other".
* `maxNumberTransactions` limits the count, but the history is capped at
  roughly the last 12 months; `priorToDate` was ignored for all values tried.

## `POST api/calendar/{year}/{route}`: not working

Every attempt returned HTTP 500 `INTERNAL_ERROR`: years 2026 and 2027, the
route from `validate` (`calendar`), with and without the `App-Context`
header (`thorntons`, `Thorntons`), and with and without the PIN in the
body. The integration doesn't call it. Collection days come from the
annual calendar PDF instead, plus the next collection from `validate`.

## What the mobile API doesn't provide

* Charges per lift, monthly cost breakdowns, pricing plan, allowances.
  The integration infers charges from balance changes it observes
  (`previous balance + top-ups − current balance`), from the day it was
  installed. It doesn't guess prices.
* The full collection calendar (see above).

## Customer website

`https://thorntonsrecycling.wis.ie` (a WIS application) has collection
statistics, transactions with charges and the calendar PDF, but its login
uses Google reCAPTCHA Enterprise. The integration doesn't automate that
login. Download the calendar PDF yourself and import it with the
`thorntons.import_calendar_pdf` action.

## Calendar PDF

Single A4 page, 12 month grids (December to November). Each day is a text
number on a filled 27×19 pt rectangle: white for no collection, otherwise
the bin's colour. A legend line reads
`Waste Collection Lift Dates (Black),Recycling Collection Lift Dates (Green),Compost Collection Lift Dates (Brown)`.
Observed fills: black `(0.129, 0.129, 0.129)`, green `(0.153, 0.529, 0.114)`,
brown `(0.369, 0.267, 0.055)` (RGB, 0–1).
