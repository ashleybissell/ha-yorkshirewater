# Changelog

## Unreleased

- Uses the new `yorkshirewater-client` library instead of `pyyorkshirewater`. It looks up the meter with the account number form the website itself uses, which fixes "No smart meter found" on accounts where the old library got a 404.
- The library signs in again from the saved email and password when the session expires, and honours Yorkshire Water's rate limit (a quiet retry, no repair issue).
- New billing sensors (diagnostic): balance outstanding, last payment amount and date, next payment date and amount, payment plan end date. Payment method and account start date are disabled by default.
- Days Yorkshire Water has not priced yet (litres but a cost of 0.00) are left out of the cost statistic and price sensors until priced, instead of counting as free.
- A CAPTCHA at sign-in is reported as its own error, pointing to the cookie method.
- Diagnostics include the library's recent request log and rate-limit state.

## 0.1.0

- First release.
- Daily usage and cost imported as external statistics for the Energy dashboard (water consumption and cost).
- Sensors for this month/year against the previous month/year, estimated/missing/leak-alarm day counts, price per m³, standing charge and account and meter details.
- Unusual usage and continuous-flow (leak) binary sensors, and a session health sensor.
- Email and password sign-in, with browser cookies as a fallback. Repairs issues when user action is needed.
- Household size option with litres-per-person-per-day sensors.
- Refresh now button and a `yorkshire_water.reimport` action.
- Diagnostics download with the raw property detail response (redacted).
- Aligned with the Integration Quality Scale up to Platinum: full config flow test coverage, strict typing, translated exceptions, icons, Home Assistant's shared HTTP client, and `quality_scale.yaml`.
- Less common sensors are disabled by default.
