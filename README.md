# Yorkshire Water for Home Assistant

[![Validate](https://github.com/ashleybissell/ha-yorkshirewater/actions/workflows/validate.yml/badge.svg)](https://github.com/ashleybissell/ha-yorkshirewater/actions/workflows/validate.yml)
[![Tests](https://github.com/ashleybissell/ha-yorkshirewater/actions/workflows/tests.yml/badge.svg)](https://github.com/ashleybissell/ha-yorkshirewater/actions/workflows/tests.yml)

A custom integration that imports daily usage from your Yorkshire Water smart meter into Home Assistant. It feeds the **Energy dashboard → Water consumption** card, including cost, and adds sensors for cost, price, leak alerts and account details.

**This project is unofficial and is not affiliated with, endorsed by or supported by Yorkshire Water Services Limited.** Yorkshire Water is a trademark of its owner; the icon here is a generic one.

It is unofficial. It uses the same private API as my.yorkshirewater.com, through the [`yorkshirewater-client`](https://github.com/ashleybissell/yorkshirewater-client) library (same author, installed by Home Assistant from a tagged GitHub release), so it can stop working whenever Yorkshire Water changes their site.

## What it does

Yorkshire Water publishes each day's usage a day or two late through its online account. This integration signs in on your behalf, fetches that usage, and records it in Home Assistant's long-term statistics on the correct day, so the Energy dashboard's water card, cost included, is accurate. It also provides sensors for cost, price, leak and unusual-usage alerts, and account details. It polls Yorkshire Water's cloud; nothing is installed on your meter or network.

## Supported devices and functions

- **Supported:** one Yorkshire Water smart meter per config entry (one property). Add the integration again for a second property. The meter must be **live**, with usage showing under "Your usage" in your online account.
- **Not supported:** meters that are not yet live, unmetered (rateable value) properties, other water companies, and anything that writes to your account (there are no write functions, only the local refresh and re-import actions).
- **Functions:** Energy dashboard consumption and cost statistics, daily and period sensors, comparisons, day flags, leak (continuous flow) and unusual-usage detection, per-person usage, refresh button, `reimport` action, diagnostics, Repairs for expired sessions.

## Requirements

- Home Assistant 2026.4 or later.
- A Yorkshire Water smart meter that is **live**, meaning usage already appears under "Your usage" in your online account.

## Install

**Marketplace (Home Assistant 2026.11 and later, or HACS):**

1. Go to **Settings → Marketplace** (HACS users: HACS → ⋮ → Custom repositories).
2. Choose **Add from link** and enter `ashleybissell/ha-yorkshirewater`, then install **Yorkshire Water**. Once the project is in the catalog you can find it by searching.
3. Restart Home Assistant if asked.
4. Go to **Settings → Devices & services → Add integration → Yorkshire Water**.

**Manually:** copy `custom_components/yorkshire_water` into `/config/custom_components/`, restart Home Assistant, then add the integration as in step 4.

## Signing in

Add the integration and choose how to sign in:

- **Email and password (recommended).** Home Assistant signs in the way the website's login form does, and signs in again by itself whenever the session expires, so you shouldn't need to do anything. If Yorkshire Water rejects the saved password, you get a Repairs issue and a re-authenticate prompt.
- **Paste browser cookies (fallback).** Sign in at <https://my.yorkshirewater.com>, then in DevTools (F12) → Application/Storage → Cookies → `https://login.yorkshirewater.com`, copy the cookies as `name=value; name2=value2` (at least `idsrv` and `idsrv.session`; a cookie-editor JSON export also works), and paste them. Close the tab without clicking Log out.

**Password login caveat.** The login form has a reCAPTCHA field, which this integration leaves empty. That works only while Yorkshire Water does not enforce it, and I could not test it against a live account. If it stops working you will see a "login page has changed" or "rejected" error: switch to cookies via **Reconfigure**.

**Where the password is kept.** It is stored in Home Assistant's config-entry storage (`.storage/core.config_entries`), like every integration's credentials. It is masked in the UI and removed from downloaded diagnostics. Home Assistant has no separate secrets store for UI-configured integrations (`secrets.yaml` only works with YAML), so protect your Home Assistant backups and use encrypted backups.

## Energy dashboard

The integration writes two **external statistics**, with each day's total placed at local midnight. This works around Yorkshire Water publishing data a day or two late: the readings still land on the correct day. The last 10 days are re-imported on every refresh, so corrections and late data overwrite earlier values.

In **Settings → Dashboards → Energy → Water consumption → Add water source**:

- **Water usage:** `Yorkshire Water <meter> water consumption` (m³)
- **Cost:** "Use an entity tracking the total costs", then `Yorkshire Water <meter> water cost` (GBP)
  - Alternatively, choose "Use an entity with current price" with `sensor.yorkshire_water_meter_water_price`. The cost statistic is more accurate.

On first setup, history is backfilled from the meter start date, up to two years. Do not pick the `Total consumption` sensor for the dashboard. It updates at polling time rather than on the day the water was used, so its timing is wrong.

## Entities

| Entity | Notes |
|---|---|
| Latest day consumption / cost | The most recent day Yorkshire Water has published (the date is in an attribute) |
| Consumption / cost this month | Month to date |
| Consumption / cost this year | From Yorkshire Water's yearly summary |
| Total consumption / Total cost | Running totals of everything imported |
| Water price, Clean water price, Sewerage price | Effective £/m³, worked out from the last 30 days of Yorkshire Water's standard-tariff costs |
| Continuous flow (binary, problem) | On when Yorkshire Water flags a likely leak. Attributes give the flow rate in L/h and the estimated cost per day |
| Account number, Account status, Meter reference, Meter start date, Meter status, Last reading date, Last refreshed | Diagnostic |
| Property address | Diagnostic, **disabled by default** |

Some sensors are **disabled by default** to keep the entity list short: last month and last year figures (and their cost), the clean-water price, the standing charge, the estimated and missing day counts, the account number, meter start date and property address. Enable any of them from the entity's settings.

## Everything is configured in the UI

There is no YAML. Setup, re-authentication, cost settings and alert thresholds are all in **Settings → Devices & services → Yorkshire Water**:

- **Reconfigure** (three-dot menu): paste fresh cookies at any time.
- **Configure**: include sewerage, daily standing charge, and the unusual-usage thresholds.
- **Download diagnostics**: redacted, and includes the raw property-detail response, which shows whether Yorkshire Water exposes any billing fields.

## Session health

The session is renewed every 10 minutes and the renewed cookies are saved. With a saved password, an expired session is replaced automatically. Without one, or if renewals fail twice in a row, a **Repairs** warning appears ("Yorkshire Water session is failing to renew") before the session lapses. If it has expired, an error appears and a re-authenticate prompt starts. Both can be fixed straight from the Repairs panel by pasting new cookies, and they clear on their own once the session works again. The `Session` diagnostic binary sensor goes off at the same time, so you can send a phone notification from an automation.

## Comparisons, flags and unusual usage

- This month / last month to date / last month, and this year / last year to date / last year, each for consumption and cost, plus % change sensors for month and year. Last-year figures stay unknown until the meter has a full previous year of data.
- Estimated, missing and leak-alarm day counts for this month, with the dates for the last 30 days in attributes.
- **Unusual usage** turns on when the latest day is at least 2× the median of the previous 30 days and at least 150 L above it (both adjustable). It needs 7 days of history.
- **Standing charge** sensor (£/day) shows the value from your options; it is added to all cost figures.

## Refresh and re-import

- **Refresh now** button: pulls the latest data straight away. It re-imports the last ~10 days, like the automatic refresh.
- **`yorkshire_water.reimport` action** (Developer tools → Actions): fetches usage again from a start date up to today and rewrites the Energy dashboard statistics. Use it to fix gaps or corrected readings further back. It always runs up to today, because each day's statistic is a running total.

## Options

- **Number of people in the household**: turns on the litres-per-person-per-day sensors (latest day, and 30-day average). 0 leaves them off.
- **Include sewerage charges**: turn this off if you have a septic tank or cesspit.
- **Daily standing charge (GBP/day)**: added to every day's cost so the cost totals match your bill. Use (annual standing charges ÷ 365); leave at 0 to exclude.

Yorkshire Water's daily figures are standard-tariff volumetric charges. If you are on a social tariff or a discount scheme, the costs will not match your bill exactly.

## Configuration parameters

| Where | Setting | Meaning |
|---|---|---|
| Setup | Email and password | Your my.yorkshirewater.com login. Used to sign in again when the session expires |
| Setup | Cookies | Alternative to a password: browser cookies for `login.yorkshirewater.com` |
| Setup | Meter | Only asked if the account has several properties with a smart meter |
| Options | Include sewerage charges | On by default. Turn off for septic tank or cesspit |
| Options | Daily standing charge | GBP per day added to every day's cost. 0 excludes it |
| Options | Number of people in the household | Turns on the per-person sensors. 0 leaves them off |
| Options | Unusual usage multiple | A day is unusual at this many times a typical day (default 2) |
| Options | Unusual usage minimum extra litres | …and at least this many litres above a typical day (default 150) |

Changing an option reloads the integration.

## Actions

- `yorkshire_water.reimport` with `config_entry_id` (the meter) and `start_date`: fetch usage again from that date to today and rewrite the statistics. Use it after Yorkshire Water corrects old readings.
- The **Refresh now** button is the same as an automatic refresh, run on demand.

## Data refresh

- Session keep-alive: every 10 minutes (the login session lapses after about 30 minutes idle).
- Usage data: every 3 hours. Yorkshire Water only publishes a day's figures a day or two later, so polling faster adds nothing.
- Each refresh re-imports the last 10 days, so late or corrected data replaces earlier values.

## Examples

Notify your phone when the session needs attention:

```yaml
automation:
  - alias: Yorkshire Water session problem
    triggers:
      - trigger: state
        entity_id: binary_sensor.yorkshire_water_meter_session
        to: "off"
    actions:
      - action: notify.mobile_app_phone
        data:
          message: Yorkshire Water login needs attention, see Repairs.
```

Notify on a possible leak or unusually high day:

```yaml
automation:
  - alias: Yorkshire Water leak
    triggers:
      - trigger: state
        entity_id:
          - binary_sensor.yorkshire_water_meter_continuous_flow
          - binary_sensor.yorkshire_water_meter_unusual_usage
        to: "on"
    actions:
      - action: notify.mobile_app_phone
        data:
          message: "{{ trigger.to_state.name }}: check for a leak."
```

Fix a gap in the history:

```yaml
action: yorkshire_water.reimport
data:
  config_entry_id: 0123456789abcdef   # pick the meter in the UI editor
  start_date: "2026-11-01"
```

(Your entity IDs depend on the meter's device name; check **Settings → Entities**.)

## Use cases

- Track water the way you track electricity, in the Energy dashboard, with cost.
- Get told early about a running toilet or burst pipe (continuous flow) or an odd day (unusual usage).
- Compare this month and year with last month and year.
- See litres per person per day for your household.

## Known limitations

- Unofficial: it uses a private API and the website's login, and can break when Yorkshire Water changes either.
- Password sign-in leaves the login form's reCAPTCHA field empty and has not been verified against a live account. Cookies are the fallback.
- Data is a day or two behind, and costs are the standard tariff's per-litre charges (plus your standing charge). Social tariffs and discounts are not reflected.
- Supports one meter per entry; no discovery is possible because the data is in your online account, not on your network.
- Last year's figures need a full previous year of history on the meter.

## Troubleshooting

- **No data after setup:** the meter may be live but not yet publishing. Check "Your usage" on the website. Then press **Refresh now**.
- **"Login page has changed" or "rejected" when signing in:** use **Reconfigure** and paste cookies instead.
- **Repairs says the session is failing to renew:** open the issue and sign in again. With a saved password this normally fixes itself.
- **Energy dashboard shows nothing for today:** expected; the newest day is published a day or two late and appears on its own day.
- **A day is wrong or missing:** run `yorkshire_water.reimport` from before that day.
- **Reporting a bug:** **Download diagnostics** (personal data is redacted) and attach it to the issue. Enable debug logging from the integration page if asked.

## Removing the integration

1. Go to **Settings → Devices & services → Yorkshire Water**, open the three-dot menu on the meter and choose **Delete**.
2. This removes the device, entities and Repairs issues, and **deletes the imported consumption and cost statistics** for that meter. Remove the water source from the Energy dashboard first, or it will show a missing statistic.
3. If you installed it through the Marketplace, uninstall it there too. If you copied it manually, delete `/config/custom_components/yorkshire_water/` and restart.

## Releasing

Go to **Actions → Release → Run workflow** and enter the version (for example `0.2.0`; use `0.3.0-beta.1` for a pre-release). The workflow first runs the same checks as every push (Hassfest, the HACS validator, lint, mypy and the tests) and stops if any fail. Then it writes the version into `manifest.json`, commits it to the branch you ran it from, tags that commit `v0.2.0`, and publishes a GitHub release with a zip. You never edit the manifest version by hand. Add notes for the release to `CHANGELOG.md` before running it.

The workflow pushes a commit, so if the default branch is protected, allow GitHub Actions to push to it. The library requirement in `manifest.json` must match `requirements_test.txt` (a test checks this). It points at a tag of the library repository, so push and tag the library (for example `v0.1.0`) before releasing the integration; Dependabot proposes updates to the latter.

## Development

```bash
pip install -r requirements_test.txt
pytest          # fails if total coverage drops below 95% or config_flow.py below 100%
ruff check . && mypy
```

### Quality scale

[`quality_scale.yaml`](custom_components/yorkshire_water/quality_scale.yaml) tracks every Integration Quality Scale rule up to Platinum, with a reason for each exemption. Custom integrations cannot be awarded a tier (only integrations in Home Assistant core are reviewed and badged), but the code is built to those rules so it could be proposed for core.
