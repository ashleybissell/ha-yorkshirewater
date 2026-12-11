# Changelog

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
