"""Data coordinator for the Yorkshire Water integration.

Two jobs run on one timer:

* Every 10 minutes the Yorkshire Water login session is renewed, because it
  expires after about 30 minutes of inactivity.
* Every few hours, recent daily consumption is pulled and written to Home
  Assistant's long-term statistics as external statistics. Each day goes in at
  local midnight, so the Energy dashboard puts usage on the correct day even
  though Yorkshire Water publishes it late.

The coordinator also keeps the daily history in memory (from 1 January last
year, or the meter start date if later). That history feeds the period,
comparison, flag and unusual-usage sensors. After the first refresh it only
needs topping up with the most recent days.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median
from typing import TYPE_CHECKING

import httpx
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify
from homeassistant.util.unit_conversion import VolumeConverter
from pyyorkshirewater import (
    CookieSessionExpiredError,
    CurrentConsumption,
    DailyConsumptionPoint,
    YorkshireWaterAuthError,
    YorkshireWaterClient,
    YorkshireWaterError,
    YorkshireWaterRateLimitError,
)

from .const import (
    CONF_COOKIES,
    CONF_EMAIL,
    CONF_HOUSEHOLD_SIZE,
    CONF_INCLUDE_SEWERAGE,
    CONF_METER_REFERENCE,
    CONF_METER_START_DATE,
    CONF_PASSWORD,
    CONF_STANDING_CHARGE,
    CONF_UNUSUAL_FACTOR,
    CONF_UNUSUAL_MIN_EXCESS,
    CURRENCY,
    DATA_REFRESH_INTERVAL,
    DEFAULT_HOUSEHOLD_SIZE,
    DEFAULT_INCLUDE_SEWERAGE,
    DEFAULT_STANDING_CHARGE,
    DEFAULT_UNUSUAL_FACTOR,
    DEFAULT_UNUSUAL_MIN_EXCESS,
    DOMAIN,
    FETCH_CHUNK_DAYS,
    FLAG_HISTORY_DAYS,
    HEARTBEAT_INTERVAL,
    MAX_BACKFILL_DAYS,
    PER_PERSON_WINDOW_DAYS,
    RATE_WINDOW_DAYS,
    REIMPORT_DAYS,
    UNUSUAL_BASELINE_DAYS,
    UNUSUAL_MIN_BASELINE_SAMPLES,
)
from .password_login import PasswordLoginError, async_password_login

if TYPE_CHECKING:
    from . import YorkshireWaterConfigEntry

_LOGGER = logging.getLogger(__name__)

# Consecutive failed session renewals before warning the user (10 min each).
SESSION_WARN_AFTER_FAILURES = 2

# Period keys used by sensors.
PERIOD_MONTH = "month"
PERIOD_LAST_MONTH = "last_month"
PERIOD_LAST_MONTH_TO_DATE = "last_month_to_date"
PERIOD_YEAR = "year"
PERIOD_LAST_YEAR = "last_year"
PERIOD_LAST_YEAR_TO_DATE = "last_year_to_date"


def _is_valid(point: DailyConsumptionPoint) -> bool:
    return (
        point.point_date is not None
        and not point.is_missing
        and point.total_consumption_litres is not None
    )


def _litres(point: DailyConsumptionPoint) -> float:
    """Litres for a day that has passed `_is_valid` (never None there)."""
    return point.total_consumption_litres or 0.0


def _day_of(point: DailyConsumptionPoint) -> date:
    """Date for a day that has passed `_is_valid` (never None there)."""
    assert point.point_date is not None
    return point.point_date


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _prev_month_start(d: date) -> date:
    first = d.replace(day=1)
    return (first - timedelta(days=1)).replace(day=1)


def _same_day_last_year(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29 February
        return d.replace(year=d.year - 1, day=28)


@dataclass(slots=True)
class PeriodTotal:
    """Usage and cost over a date range (inclusive)."""

    start: date
    end: date
    litres: float
    volumetric_cost: float
    standing_cost: float
    days_with_data: int

    @property
    def cost(self) -> float:
        """Volumetric plus standing charges."""
        return round(self.volumetric_cost + self.standing_cost, 2)


@dataclass(slots=True)
class DayAssessment:
    """Unusual-usage verdict for one day."""

    day: date
    litres: float
    typical_litres: float | None
    ratio: float | None
    unusual: bool | None


@dataclass(slots=True)
class YorkshireWaterData:
    """Snapshot handed to entities."""

    latest_day: DailyConsumptionPoint | None = None
    latest_day_cost: float | None = None
    as_of: date | None = None
    periods: dict[str, PeriodTotal | None] = field(default_factory=dict)
    total_m3: float | None = None
    total_cost: float | None = None
    clean_water_rate: float | None = None
    sewerage_rate: float | None = None
    water_rate: float | None = None
    current: CurrentConsumption | None = None
    last_refresh: datetime | None = None
    # Per-person usage (None until a household size is set).
    per_person_latest: float | None = None
    per_person_average: float | None = None
    # Per-day flags.
    month_estimated_days: int | None = None
    month_missing_days: int | None = None
    month_leak_days: int | None = None
    estimated_dates: list[date] = field(default_factory=list)
    missing_dates: list[date] = field(default_factory=list)
    leak_dates: list[date] = field(default_factory=list)
    # Unusual usage.
    latest_assessment: DayAssessment | None = None
    unusual_dates: list[date] = field(default_factory=list)

    def period(self, key: str) -> PeriodTotal | None:
        """Return a period total, or None if it can't be worked out fully."""
        return self.periods.get(key)

    def change_pct(self, current: str, previous: str, attr: str) -> float | None:
        """Percentage change of `attr` between two periods."""
        cur, prev = self.period(current), self.period(previous)
        if cur is None or prev is None:
            return None
        cur_v = float(getattr(cur, attr))
        prev_v = float(getattr(prev, attr))
        if not prev_v:
            return None
        return round((cur_v - prev_v) / prev_v * 100, 1)


class YorkshireWaterCoordinator(DataUpdateCoordinator[YorkshireWaterData]):
    """Keeps the session alive and imports smart meter data."""

    config_entry: YorkshireWaterConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: YorkshireWaterConfigEntry,
        client: YorkshireWaterClient,
        http: httpx.AsyncClient,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=HEARTBEAT_INTERVAL,
        )
        self.client = client
        self._http = http
        self.meter_reference: str = entry.data[CONF_METER_REFERENCE]
        slug = slugify(self.meter_reference)
        self.consumption_statistic_id = f"{DOMAIN}:{slug}_water_consumption"
        self.cost_statistic_id = f"{DOMAIN}:{slug}_water_cost"
        self._last_full_refresh: datetime | None = None
        self._history: dict[date, DailyConsumptionPoint] = {}
        self._history_from: date | None = None
        self._failures = 0
        self.session_ok = True

    # ------------------------------------------------------------------ options

    def _option(self, key: str, default: float) -> float:
        return float(self.config_entry.options.get(key, default))

    @property
    def standing_charge(self) -> float:
        """Daily standing charge in GBP added to cost (0 disables)."""
        return self._option(CONF_STANDING_CHARGE, DEFAULT_STANDING_CHARGE)

    @property
    def include_sewerage(self) -> bool:
        """Whether sewerage charges are included in cost figures."""
        return bool(
            self.config_entry.options.get(CONF_INCLUDE_SEWERAGE, DEFAULT_INCLUDE_SEWERAGE)
        )

    @property
    def household_size(self) -> int:
        """Number of people in the household (0 = not set)."""
        return int(self._option(CONF_HOUSEHOLD_SIZE, DEFAULT_HOUSEHOLD_SIZE))

    @property
    def unusual_factor(self) -> float:
        """Multiple of a typical day that counts as unusual."""
        return self._option(CONF_UNUSUAL_FACTOR, DEFAULT_UNUSUAL_FACTOR)

    @property
    def unusual_min_excess(self) -> float:
        """Minimum litres above typical that counts as unusual."""
        return self._option(CONF_UNUSUAL_MIN_EXCESS, DEFAULT_UNUSUAL_MIN_EXCESS)

    @property
    def meter_start_date(self) -> date | None:
        """Meter start (move-in) date recorded at setup."""
        raw = self.config_entry.data.get(CONF_METER_START_DATE)
        try:
            return date.fromisoformat(raw) if raw else None
        except ValueError:
            return None

    def volumetric_cost(self, point: DailyConsumptionPoint) -> float | None:
        """Per-litre charges for one day under the configured rules."""
        clean = point.clean_water_cost
        sewer = point.sewerage_cost
        if clean is None and sewer is None:
            if not self.include_sewerage or point.total_cost is None:
                return None
            return point.total_cost
        return (clean or 0.0) + ((sewer or 0.0) if self.include_sewerage else 0.0)

    def day_cost(self, point: DailyConsumptionPoint) -> float | None:
        """Total cost of one day, including the standing charge."""
        volumetric = self.volumetric_cost(point)
        return None if volumetric is None else volumetric + self.standing_charge

    # ------------------------------------------------------------------ update

    async def _async_update_data(self) -> YorkshireWaterData:
        try:
            try:
                data = await self._async_update_once()
            except CookieSessionExpiredError as err:
                if not await self._async_relogin(err):
                    raise
                data = await self._async_update_once()
        except CookieSessionExpiredError as err:
            self.session_ok = False
            self._async_raise_issue("session_expired", ir.IssueSeverity.ERROR)
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="session_expired"
            ) from err
        except ConfigEntryAuthFailed:
            self.session_ok = False
            self._async_raise_issue("session_expired", ir.IssueSeverity.ERROR)
            raise
        except YorkshireWaterRateLimitError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="rate_limited",
                retry_after=err.retry_after,
            ) from err
        except YorkshireWaterAuthError as err:
            self._async_session_failed()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="session_renewal_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except YorkshireWaterError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err
        else:
            self._failures = 0
            self.session_ok = True
            for issue in ("session_expired", "session_at_risk"):
                ir.async_delete_issue(self.hass, DOMAIN, f"{issue}_{self.config_entry.entry_id}")
        finally:
            self._async_persist_cookies()
        return data

    async def _async_update_once(self) -> YorkshireWaterData:
        if (
            self.data is None
            or self._last_full_refresh is None
            or dt_util.utcnow() - self._last_full_refresh >= DATA_REFRESH_INTERVAL
        ):
            data = await self._async_full_refresh()
            self._last_full_refresh = dt_util.utcnow()
            return data
        await self.client.refresh_token()
        return self.data

    async def _async_relogin(self, original: Exception) -> bool:
        """Sign in again with the stored email and password.

        Returns False if no password is stored (the user has to paste new
        cookies). Raises ConfigEntryAuthFailed if the password is rejected and
        UpdateFailed on a network problem, so a blip never forces re-auth.
        """
        email = self.config_entry.data.get(CONF_EMAIL)
        password = self.config_entry.data.get(CONF_PASSWORD)
        if not email or not password:
            return False
        _LOGGER.info("Yorkshire Water session expired, signing in again")
        try:
            cookies = await async_password_login(self.hass, email, password)
        except PasswordLoginError as err:
            if err.reason == "cannot_connect":
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="login_unreachable",
                    translation_placeholders={"error": str(err)},
                ) from original
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="login_rejected",
                translation_placeholders={"reason": err.reason},
            ) from original
        client = YorkshireWaterClient(cookies=cookies, http_client=self._http)
        await client.login()
        self.client = client
        self._last_full_refresh = None
        return True

    async def async_refresh_now(self) -> None:
        """Pull everything again straight away (the Refresh button)."""
        self._last_full_refresh = None
        await self.async_refresh()
        if not self.last_update_success and self.last_exception:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="refresh_failed",
                translation_placeholders={"error": str(self.last_exception)},
            )

    async def async_reimport(self, start: date) -> None:
        """Re-import usage from `start` up to today.

        Always runs to today, because each day's statistic is a running total:
        changing earlier days changes every later total.
        """
        today = dt_util.now().date()
        earliest = today - timedelta(days=MAX_BACKFILL_DAYS)
        if (meter_start := self.meter_start_date) and meter_start > earliest:
            earliest = meter_start
        start = min(max(start, earliest), today)
        try:
            days = await self._async_fetch_days(start, today, earliest)
            self._merge_history(days, start, today)
            current = await self.client.get_current_consumption(
                meter_reference=self.meter_reference
            )
            total_m3, total_cost = await self._async_import_statistics(days)
        except CookieSessionExpiredError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="reimport_session_expired"
            ) from err
        except YorkshireWaterError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="reimport_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        self.async_set_updated_data(self._build_data(current, total_m3, total_cost, today))

    def _async_session_failed(self) -> None:
        """Warn before the ~30 minute session window closes."""
        self._failures += 1
        if self._failures >= SESSION_WARN_AFTER_FAILURES:
            self.session_ok = False
            self._async_raise_issue("session_at_risk", ir.IssueSeverity.WARNING)
            # Repeated failures don't notify listeners on their own.
            self.async_update_listeners()

    def _async_raise_issue(self, key: str, severity: ir.IssueSeverity) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{key}_{self.config_entry.entry_id}",
            is_fixable=True,
            is_persistent=False,
            severity=severity,
            translation_key=key,
            translation_placeholders={"meter": self.meter_reference},
            data={"entry_id": self.config_entry.entry_id},
        )

    @callback
    def _async_persist_cookies(self) -> None:
        """Save rotated IdP cookies so a restart can resume the session."""
        cookies = self.client.cookies
        if cookies and cookies != self.config_entry.data.get(CONF_COOKIES):
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_COOKIES: cookies},
            )

    async def _async_full_refresh(self) -> YorkshireWaterData:
        today = dt_util.now().date()
        earliest = today - timedelta(days=MAX_BACKFILL_DAYS)
        if (start := self.meter_start_date) and start > earliest:
            earliest = start

        # What the statistics need: everything on first import, otherwise a
        # rolling window so late or corrected days overwrite earlier values.
        last_start = await self._async_last_statistic_start()
        if last_start is None:
            stats_from = earliest
            _LOGGER.info(
                "No stored statistics for meter %s, backfilling from %s",
                self.meter_reference,
                stats_from,
            )
        else:
            stats_from = dt_util.as_local(last_start).date() - timedelta(days=REIMPORT_DAYS)

        # What the comparison sensors need: from 1 January last year, fetched
        # once per Home Assistant start.
        history_from = date(today.year - 1, 1, 1) if not self._history else today

        fetch_start = max(
            earliest, min(stats_from, history_from, today - timedelta(days=REIMPORT_DAYS))
        )
        days = await self._async_fetch_days(fetch_start, today, earliest)
        self._merge_history(days, fetch_start, today)

        current = await self.client.get_current_consumption(
            meter_reference=self.meter_reference
        )
        total_m3, total_cost = await self._async_import_statistics(days)
        return self._build_data(current, total_m3, total_cost, today)

    async def _async_fetch_days(
        self, start: date, end: date, move_in: date
    ) -> list[DailyConsumptionPoint]:
        points: dict[date, DailyConsumptionPoint] = {}
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(chunk_start + timedelta(days=FETCH_CHUNK_DAYS - 1), end)
            for point in await self.client.get_daily_consumption(
                start_date=chunk_start.isoformat(),
                end_date=chunk_end.isoformat(),
                move_in_date=move_in.isoformat(),
                meter_reference=self.meter_reference,
            ):
                if point.point_date is not None:
                    points[point.point_date] = point
            chunk_start = chunk_end + timedelta(days=1)
        return [points[d] for d in sorted(points)]

    def _merge_history(
        self, days: list[DailyConsumptionPoint], start: date, end: date
    ) -> None:
        """Replace the fetched range in the in-memory history."""
        for d in [d for d in self._history if start <= d <= end]:
            del self._history[d]
        for point in days:
            assert point.point_date is not None
            self._history[point.point_date] = point
        if self._history_from is None or start < self._history_from:
            self._history_from = start
        # Keep from 1 January last year onwards.
        keep_from = date(end.year - 1, 1, 1)
        for d in [d for d in self._history if d < keep_from]:
            del self._history[d]
        if self._history_from < keep_from:
            self._history_from = keep_from

    # -------------------------------------------------------------- statistics

    async def _async_last_statistic_start(self) -> datetime | None:
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics,
            self.hass,
            1,
            self.consumption_statistic_id,
            True,
            {"sum"},
        )
        if rows := result.get(self.consumption_statistic_id):
            return dt_util.utc_from_timestamp(rows[0]["start"])
        return None

    async def _async_last_sum(self, statistic_id: str) -> float | None:
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, statistic_id, True, {"sum"}
        )
        if rows := result.get(statistic_id):
            return rows[0].get("sum")
        return None

    async def _async_sum_before(self, statistic_id: str, before: datetime) -> float:
        """Return the running total of the last row strictly before `before`."""
        result = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            before - timedelta(days=MAX_BACKFILL_DAYS + 30),
            before,
            {statistic_id},
            "hour",
            None,
            {"sum"},
        )
        if rows := result.get(statistic_id):
            return rows[-1].get("sum") or 0.0
        return 0.0

    async def _async_import_statistics(
        self, days: list[DailyConsumptionPoint]
    ) -> tuple[float | None, float | None]:
        valid = [p for p in days if _is_valid(p)]
        if not valid:
            return (
                await self._async_last_sum(self.consumption_statistic_id),
                await self._async_last_sum(self.cost_statistic_id),
            )

        first_start = dt_util.start_of_local_day(valid[0].point_date)
        volume_sum = await self._async_sum_before(self.consumption_statistic_id, first_start)
        cost_sum = await self._async_sum_before(self.cost_statistic_id, first_start)

        volume_stats: list[StatisticData] = []
        cost_stats: list[StatisticData] = []
        for point in valid:
            start = dt_util.start_of_local_day(point.point_date)
            volume_sum += _litres(point) / 1000
            volume_stats.append(StatisticData(start=start, state=volume_sum, sum=volume_sum))
            if (cost := self.day_cost(point)) is not None:
                cost_sum += cost
                cost_stats.append(StatisticData(start=start, state=cost_sum, sum=cost_sum))

        name = f"Yorkshire Water {self.meter_reference}"
        async_add_external_statistics(
            self.hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name} water consumption",
                source=DOMAIN,
                statistic_id=self.consumption_statistic_id,
                unit_class=VolumeConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfVolume.CUBIC_METERS,
            ),
            volume_stats,
        )
        if cost_stats:
            async_add_external_statistics(
                self.hass,
                StatisticMetaData(
                    mean_type=StatisticMeanType.NONE,
                    has_sum=True,
                    name=f"{name} water cost",
                    source=DOMAIN,
                    statistic_id=self.cost_statistic_id,
                    unit_class=None,
                    unit_of_measurement=CURRENCY,
                ),
                cost_stats,
            )
        _LOGGER.debug(
            "Imported %s days of statistics for meter %s (%s to %s)",
            len(volume_stats),
            self.meter_reference,
            valid[0].point_date,
            valid[-1].point_date,
        )
        return volume_sum, (cost_sum if cost_stats else None)

    # ---------------------------------------------------------------- summary

    def _valid_between(self, start: date, end: date) -> list[DailyConsumptionPoint]:
        return [
            p
            for d, p in sorted(self._history.items())
            if start <= d <= end and _is_valid(p)
        ]

    def _period(
        self, start: date, end: date, *, require_full_history: bool
    ) -> PeriodTotal | None:
        """Totals for [start, end]. None if history doesn't cover the range."""
        if require_full_history and (
            self._history_from is None or start < self._history_from
        ):
            return None
        points = self._valid_between(start, end)
        volumetric = sum(c for p in points if (c := self.volumetric_cost(p)) is not None)
        calendar_days = max((end - start).days + 1, 0)
        return PeriodTotal(
            start=start,
            end=end,
            litres=sum(_litres(p) for p in points),
            volumetric_cost=volumetric,
            standing_cost=self.standing_charge * calendar_days,
            days_with_data=len(points),
        )

    def _assess(self, point: DailyConsumptionPoint) -> DayAssessment:
        """Compare one day to the median of the preceding baseline window."""
        day = point.point_date
        assert day is not None
        litres = point.total_consumption_litres or 0.0
        baseline = [
            _litres(p)
            for p in self._valid_between(day - timedelta(days=UNUSUAL_BASELINE_DAYS), day - timedelta(days=1))
        ]
        if len(baseline) < UNUSUAL_MIN_BASELINE_SAMPLES:
            return DayAssessment(day, litres, None, None, None)
        typical = float(median(baseline))
        ratio = round(litres / typical, 2) if typical > 0 else None
        unusual = (
            litres >= typical * self.unusual_factor
            and litres - typical >= self.unusual_min_excess
        )
        return DayAssessment(day, litres, round(typical, 1), ratio, unusual)

    def _build_data(
        self,
        current: CurrentConsumption,
        total_m3: float | None,
        total_cost: float | None,
        today: date,
    ) -> YorkshireWaterData:
        data = YorkshireWaterData(
            current=current,
            total_m3=total_m3,
            total_cost=total_cost,
            last_refresh=dt_util.utcnow(),
        )
        valid = self._valid_between(date.min, today)
        if not valid:
            return data

        latest = valid[-1]
        as_of = latest.point_date
        assert as_of is not None
        data.latest_day = latest
        data.latest_day_cost = self.day_cost(latest)
        data.as_of = as_of

        # ---- periods: current ones run to the latest published day, and the
        # comparison periods cover the same span of days.
        month_start = _month_start(today)
        prev_month_start = _prev_month_start(today)
        year_start = date(today.year, 1, 1)
        last_year_start = date(today.year - 1, 1, 1)

        periods: dict[str, PeriodTotal | None] = {
            PERIOD_MONTH: self._period(month_start, as_of, require_full_history=False)
            if as_of >= month_start
            else self._period(month_start, month_start - timedelta(days=1), require_full_history=False),
            PERIOD_YEAR: self._period(year_start, as_of, require_full_history=False),
            PERIOD_LAST_MONTH: self._period(
                prev_month_start, month_start - timedelta(days=1), require_full_history=True
            ),
            PERIOD_LAST_YEAR: self._period(
                last_year_start, year_start - timedelta(days=1), require_full_history=True
            ),
            PERIOD_LAST_MONTH_TO_DATE: None,
            PERIOD_LAST_YEAR_TO_DATE: None,
        }
        if as_of >= month_start:
            same_end = min(
                prev_month_start + timedelta(days=as_of.day - 1),
                month_start - timedelta(days=1),
            )
            periods[PERIOD_LAST_MONTH_TO_DATE] = self._period(
                prev_month_start, same_end, require_full_history=True
            )
        if as_of >= year_start:
            periods[PERIOD_LAST_YEAR_TO_DATE] = self._period(
                last_year_start, _same_day_last_year(as_of), require_full_history=True
            )
        data.periods = periods

        # ---- effective volumetric rates (GBP/m³) over the last 30 days.
        window = self._valid_between(as_of - timedelta(days=RATE_WINDOW_DAYS - 1), as_of)
        m3 = sum(_litres(p) for p in window) / 1000
        if m3 > 0:
            clean = sum(p.clean_water_cost or 0.0 for p in window)
            sewer = sum(p.sewerage_cost or 0.0 for p in window)
            if clean or sewer:
                data.clean_water_rate = round(clean / m3, 4)
                data.sewerage_rate = round(sewer / m3, 4)
                data.water_rate = round(
                    data.clean_water_rate
                    + (data.sewerage_rate if self.include_sewerage else 0.0),
                    4,
                )

        # ---- litres per person per day.
        if (people := self.household_size) > 0:
            data.per_person_latest = round(
                (latest.total_consumption_litres or 0.0) / people, 1
            )
            avg_days = self._valid_between(
                as_of - timedelta(days=PER_PERSON_WINDOW_DAYS - 1), as_of
            )
            if avg_days:
                data.per_person_average = round(
                    sum(p.total_consumption_litres or 0.0 for p in avg_days)
                    / len(avg_days)
                    / people,
                    1,
                )

        # ---- per-day flags, over the last 30 days and this month.
        flag_start = as_of - timedelta(days=FLAG_HISTORY_DAYS - 1)
        if self._history_from and flag_start < self._history_from:
            flag_start = self._history_from
        valid_dates = {p.point_date for p in valid}
        span = [flag_start + timedelta(days=i) for i in range((as_of - flag_start).days + 1)]
        data.missing_dates = [d for d in span if d not in valid_dates]
        recent = self._valid_between(flag_start, as_of)
        data.estimated_dates = [_day_of(p) for p in recent if p.is_estimated]
        data.leak_dates = [_day_of(p) for p in recent if p.continuous_flow_alarm]

        month_from = month_start
        if self._history_from and month_from < self._history_from:
            month_from = self._history_from
        if as_of >= month_from:
            month_points = self._valid_between(month_from, as_of)
            month_span = (as_of - month_from).days + 1
            data.month_missing_days = month_span - len(month_points)
            data.month_estimated_days = sum(1 for p in month_points if p.is_estimated)
            data.month_leak_days = sum(1 for p in month_points if p.continuous_flow_alarm)
        else:
            data.month_missing_days = 0
            data.month_estimated_days = 0
            data.month_leak_days = 0

        # ---- unusual usage.
        data.latest_assessment = self._assess(latest)
        data.unusual_dates = [
            a.day for p in recent if (a := self._assess(p)).unusual
        ]
        return data
