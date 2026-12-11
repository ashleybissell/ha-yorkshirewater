"""Constants for the Yorkshire Water integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "yorkshire_water"

# Config entry data keys.
CONF_COOKIES: Final = "cookies"
CONF_EMAIL: Final = "email"
CONF_PASSWORD: Final = "password"
CONF_ACCOUNT_REFERENCE: Final = "account_reference"
CONF_DISPLAY_ACCOUNT_REFERENCE: Final = "display_account_reference"
CONF_ACCOUNT_STATUS: Final = "account_status"
CONF_ADDRESS: Final = "address"
CONF_METER_REFERENCE: Final = "meter_reference"
CONF_METER_START_DATE: Final = "meter_start_date"

# Options.
CONF_STANDING_CHARGE: Final = "standing_charge"
CONF_INCLUDE_SEWERAGE: Final = "include_sewerage"
DEFAULT_STANDING_CHARGE: Final = 0.0
DEFAULT_INCLUDE_SEWERAGE: Final = True

# Unusual-usage detection: a day is unusual when it uses at least
# UNUSUAL_FACTOR times the typical (median) day of the previous
# UNUSUAL_BASELINE_DAYS, and at least UNUSUAL_MIN_EXCESS litres more.
CONF_HOUSEHOLD_SIZE: Final = "household_size"
DEFAULT_HOUSEHOLD_SIZE: Final = 0
PER_PERSON_WINDOW_DAYS: Final = 30
CONF_UNUSUAL_FACTOR: Final = "unusual_factor"
CONF_UNUSUAL_MIN_EXCESS: Final = "unusual_min_excess"
DEFAULT_UNUSUAL_FACTOR: Final = 2.0
DEFAULT_UNUSUAL_MIN_EXCESS: Final = 150.0
UNUSUAL_BASELINE_DAYS: Final = 30
UNUSUAL_MIN_BASELINE_SAMPLES: Final = 7
FLAG_HISTORY_DAYS: Final = 30

# Yorkshire Water's IdentityServer session has an idle cliff of roughly
# 30 minutes. A lightweight silent renewal every 10 minutes keeps it alive.
HEARTBEAT_INTERVAL: Final = timedelta(minutes=10)

# Smart meter data is published daily (often a day or two late), so a full
# data pull every few hours is plenty.
DATA_REFRESH_INTERVAL: Final = timedelta(hours=3)

# Re-import this many days before the newest stored statistic on every full
# refresh, so late or corrected readings overwrite earlier values.
REIMPORT_DAYS: Final = 10

# Window of daily data used for the price and month-to-date sensors.
SENSOR_WINDOW_DAYS: Final = 35
RATE_WINDOW_DAYS: Final = 30

# Backfill limit for the first import, and request chunk size.
MAX_BACKFILL_DAYS: Final = 730
FETCH_CHUNK_DAYS: Final = 90

CURRENCY: Final = "GBP"
MANUFACTURER: Final = "Yorkshire Water"
