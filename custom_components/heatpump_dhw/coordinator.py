"""Central coordinator — reads sensors, decides mode, controls hardware."""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, time as dt_time, timezone
from statistics import harmonic_mean, mean, median
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    DEADLINE_BUFFER_MINUTES,
    ANTI_BLOCK_RUN_MINUTES,
    CONF_BOILER_TEMP_SENSOR,
    CONF_DYNAMIC_PRICE_SENSOR,
    CONF_ENERGY_METER_SENSOR,
    CONF_PRICE_FORECAST_SENSOR,
    CONF_EHEATER_SETPOINT_ENTITY,
    CONF_EHEATER_SWITCH,
    CONF_HEATPUMP_SWITCH,
    CONF_NOTIFY_SERVICE,
    CONF_AMBIENT_TEMP_SENSOR,
    CONF_OUTSIDE_TEMP_SENSOR,
    CONF_POWER_SENSOR,
    CONF_PRESENCE_SENSOR,
    CONF_PV_SURPLUS_SENSOR,
    CONF_SHOWER_SCHEDULES,
    CONF_TARGET_TEMP_ENTITY,
    CONF_WEATHER_ENTITY,
    DEFAULT_ANTI_BLOCK_DAYS,
    DEFAULT_BOOST_TEMP,
    DEFAULT_BOILER_SETPOINT_OFFSET,
    DEFAULT_HEAT_RATE,
    DEFAULT_PRICE_MODE_CONSECUTIVE,
    DEFAULT_AMBIENT_TEMP,
    DEFAULT_TANK_LOSS_RATE,
    DEFAULT_BOOST_THRESHOLD_W,
    DEFAULT_LEGIONELLA_DAY,
    DEFAULT_LEGIONELLA_HOUR,
    DEFAULT_LEGIONELLA_TEMP,
    DEFAULT_NORMAL_TEMP,
    DEFAULT_PREDICTIVE_HEATING,
    DEFAULT_SOLAR_THRESHOLD_W,
    DEFAULT_TANK_VOLUME_L,
    DEFAULT_VACATION_ABSENCE_HOURS,
    DEFAULT_VACATION_MIN_TEMP,
    OPT_BOILER_SETPOINT_OFFSET,
    OPT_PREHEAT_TEMP,
    DEFAULT_PREHEAT_TEMP,
    OPT_PRICE_MODE_CONSECUTIVE,
    OPT_TANK_LOSS_RATE,
    DOMAIN,
    HEAT_RATE_BUCKET_SAMPLE_SIZE,
    HEAT_RATE_BUCKET_SIZE_C,
    HEAT_RATE_SAMPLE_MIN_HOURS,
    HEAT_RATE_SAMPLE_MIN_RATE,
    HEAT_UP_SAMPLE_SIZE,
    LEGIONELLA_MAX_RUN_MINUTES,
    MAX_METER_DELTA_KWH,
    METER_DIP_TOLERANCE_KWH,
    METER_RESET_CONFIRM_MINUTES,
    MIN_CYCLE_MINUTES,
    MIN_HEAT_UP_SAMPLE_MINUTES,
    DRAW_OFF_DROP_C,
    DRAW_OFF_WINDOW_MINUTES,
    LOSS_CONFIRM_MINUTES,
    LOSS_SETTLE_MINUTES,
    LOSS_WINDOW_DROP_C,
    MIN_PERIOD_COP_KWH,
    MIN_SESSION_COP_KWH,
    STARTUP_LAG_MAX_MINUTES,
    STARTUP_LAG_RISE_C,
    MODE_ANTI_BLOCK,
    MODE_BOOST,
    MODE_IDLE,
    MODE_LEGIONELLA,
    MODE_MANUAL,
    MODE_PRICE,
    MODE_SCHEDULE,
    MODE_SOLAR,
    MODE_VACATION,
    OPT_ANTI_BLOCK_DAYS,
    OPT_BOOST_MODE_ENABLED,
    OPT_BOOST_TEMP,
    OPT_BOOST_THRESHOLD_W,
    OPT_LEGIONELLA_DAY,
    OPT_LEGIONELLA_HOUR,
    OPT_LEGIONELLA_MODE_ENABLED,
    OPT_LEGIONELLA_TEMP,
    OPT_NORMAL_TEMP,
    OPT_PREDICTIVE_HEATING,
    OPT_PRICE_MODE_ENABLED,
    OPT_SOLAR_MODE_ENABLED,
    OPT_SOLAR_THRESHOLD_W,
    OPT_TANK_VOLUME_L,
    OPT_VACATION_ABSENCE_HOURS,
    OPT_VACATION_MIN_TEMP,
    STORAGE_KEY,
    STORAGE_VERSION,
    OPT_PRICE_THRESHOLD_EUR,
    DEFAULT_PRICE_THRESHOLD_EUR,
    PRICE_PLAUSIBLE_MAX_EUR,
    PRICE_PLAUSIBLE_MIN_EUR,
    START_PENALTY_EUR,
    ZONNEPLAN_QUARTER_DIVISOR,
    SUNNY_CONDITIONS,
    SURPLUS_STOP_DELAY_MINUTES,
    WEATHER_REFRESH_MINUTES,
    MIN_LIFT_C,
    TEMP_HYSTERESIS,
    UPDATE_INTERVAL,
    WATER_SPECIFIC_HEAT_KJ,
)

_LOGGER = logging.getLogger(__name__)


def _integer_price_divisor(raw_values: list[float]) -> float:
    """Return the divisor that turns an integer price feed into €/kWh.

    Zonneplan reports the price as an integer fraction of a euro but does not
    say which fraction, and it is not the documented millionths everywhere: the
    feed this was tested against needs ten-millionths (3_678_023 → €0,3678023,
    exactly what that integration's own price sensor reports), while dividing by
    a million gave €3,68/kWh.

    Picking cheap hours only compares prices with each other, so a factor ten
    cancels out and the error stayed invisible for a long time. It does not
    cancel out against an absolute price cap, which is what brought it to light.

    The two candidates are a factor ten apart, so at most one of them can put a
    consumer tariff inside its plausible range.
    """
    if not raw_values:
        return 1_000_000.0
    typical = median(abs(v) for v in raw_values)
    for divisor in (1_000_000.0, 10_000_000.0):
        if PRICE_PLAUSIBLE_MIN_EUR <= typical / divisor <= PRICE_PLAUSIBLE_MAX_EUR:
            return divisor
    return 10_000_000.0


class DHWCoordinator(DataUpdateCoordinator):
    """Polls sensors, determines heating mode, and controls the boiler."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.entry = entry
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)

        # Runtime state
        self._active_mode: str = MODE_IDLE
        # Mode the hardware was last set up for. _active_mode can run ahead of it
        # while the anti-short-cycle timer holds back a start or a stop.
        self._applied_mode: str = MODE_IDLE
        # Forecast for the coming daylight, refreshed by _refresh_sunny_forecast
        # because the weather entity no longer carries it as an attribute.
        self._sunny_ahead: bool = False
        self._weather_checked: datetime | None = None
        self._heating: bool = False
        self._last_switch_time: datetime | None = None
        self._anti_block_start: datetime | None = None
        # Shower an emergency session was started for; see _decide_price_schedule
        self._emergency_shower: datetime | None = None
        # Since when a running solar/boost session has had too little surplus
        self._surplus_low_since: datetime | None = None

        # Session tracking
        self._session_start: datetime | None = None
        self._session_start_temp: float | None = None
        self._session_start_meter: float | None = None
        self._last_session: dict = {}
        self._session_notified: bool = False
        self._session_target_temp: float | None = None
        # Highest temperature already counted as stored heat this session; see
        # _counted_rise. _draw_off is set while the tank is being emptied.
        self._thermal_ref_temp: float | None = None
        self._draw_off: bool = False

        # Storage load state. _store_loaded gates _save_state: a coordinator whose
        # async_setup did not run to completion holds __init__ defaults, not the
        # stored values, and must never be allowed to persist those over good data.
        self._store_loaded: bool = False
        self._store_existed: bool = False
        self._stopped: bool = False

        # Energy meter tracking
        self._energy_meter_prev: float | None = None
        self._meter_last: float | None = None  # last reading accepted by _usable_meter
        self._meter_low_since: datetime | None = None
        self._month_start_meter: float | None = None
        self._year_start_meter: float | None = None

        # Persisted data (loaded from storage)
        self._heat_up_samples: list[float] = []
        self._cop_sessions: list[list[float]] = []  # [thermal_kwh, heating_kwh] per completed session
        self._loss_samples: list[float] = []  # °C/hour tank heat loss measurements
        self._heat_rate_samples: list[float] = []  # °C/hour heating rate measurements
        # Minutes from pump-on until the tank sensor moves; see _startup_lag_minutes.
        # _session_rise_seen: nothing left to measure in the current session.
        self._lag_samples: list[float] = []
        self._session_rise_seen: bool = True
        # The lag is cold water below the sensor. _cold_from: since when and from
        # what temperature the sensor waits for this session's heat, None once it
        # arrived; see _watch_for_heat.
        self._cold_from: tuple[datetime, float] | None = None
        # _mixed_at: when and at what temperature the pump last left the tank
        # stirred, None once water may have been drawn off since. _session_mixed:
        # it would do so now, as this session's heat has reached the sensor, or the
        # tank was stirred to begin with and nothing has been drawn off yet.
        self._mixed_at: tuple[datetime, float] | None = None
        self._session_mixed: bool = False
        # Readings of the last DRAW_OFF_WINDOW_MINUTES since the stop.
        self._recent_temps: list[tuple[datetime, float]] = []
        self._heat_rate_by_temp: dict[int, list[float]] = {}  # bucket floor °C -> rate samples
        self._last_heat_rate_temp: float | None = None  # baseline for curve learning
        self._last_heat_rate_time: datetime | None = None
        self._last_legionella_run: datetime | None = None
        self._legionella_active: bool = False
        self._legionella_start: datetime | None = None
        self._legionella_timed_out: bool = False
        self._last_pump_run: datetime | None = None
        self._monthly_kwh: float = 0.0
        self._monthly_cost: float = 0.0
        # Booked while the price sensor is unavailable, see _track_session.
        self._last_price_eur: float | None = None
        self._monthly_month: int = datetime.now().month
        self._yearly_kwh: float = 0.0
        self._yearly_cost: float = 0.0
        self._yearly_year: int = datetime.now().year
        # Period COP: thermal energy into the water vs. electricity while heating.
        # Standby draw is left out on purpose, same as the session COP.
        self._monthly_thermal_kwh: float = 0.0
        self._monthly_heating_kwh: float = 0.0
        self._yearly_thermal_kwh: float = 0.0
        self._yearly_heating_kwh: float = 0.0

        # Standing-loss window, see _learn_heat_loss: the reading it starts at and
        # when, with no time yet while it waits for the first step down. A finished
        # window waits in _loss_pending, (end, k), until it is confirmed.
        self._loss_window_temp: float | None = None
        self._loss_window_start: datetime | None = None
        self._loss_pending: tuple[datetime, float] | None = None

        # Mode switches — toggled by switch entities
        self.solar_mode_enabled: bool = True
        self.price_mode_enabled: bool = True
        self.boost_mode_enabled: bool = True
        self.legionella_mode_enabled: bool = True
        self.vacation_mode_enabled: bool = False

        self._manual_heat: bool = False
        self._manual_heat_since: datetime | None = None   # tijdstip van activatie

        # Absence tracking for delayed vacation mode
        self._absence_start: datetime | None = None
        self._vacation_manual: bool = False   # handmatig "op vakantie" gezet
        self._vacation_active: bool = False

        # Track sent shower warnings to avoid spam
        self._shower_warning_sent: set[str] = set()

        self._next_heating: datetime | None = None
        self._planned_slots: list[str] = []

    # ------------------------------------------------------------------
    # Public properties for switch entities
    # ------------------------------------------------------------------

    @property
    def manual_heat_enabled(self) -> bool:
        return self._manual_heat

    @manual_heat_enabled.setter
    def manual_heat_enabled(self, value: bool) -> None:
        self._manual_heat = value
        self._manual_heat_since = dt_util.now() if value else None

    # ------------------------------------------------------------------
    # Setup / teardown
    # ------------------------------------------------------------------

    async def async_setup(self) -> None:
        raw_stored = await self._store.async_load()
        self._store_existed = raw_stored is not None
        stored = raw_stored or {}
        self._heat_up_samples = stored.get("heat_up_samples", [])
        # cop_sessions replaced cop_samples (bare ratios) in 1.2.88. The old ratios
        # can't be energy-weighted and were ~20% high from the °C/kWh loss bug, so
        # they are dropped rather than migrated.
        self._cop_sessions = stored.get("cop_sessions", [])
        # loss_samples holds normalised k values (°C/h per °C ΔT) since storage_version
        # 2, and since 3 none with a draw-off in it: up to 1.2.102 those were learned
        # as standing loss, up to 1.29 °C/h on a tank that loses 0.30. Older samples
        # are dropped once.
        if stored.get("storage_version", 1) >= 3:
            self._loss_samples = stored.get("loss_samples", [])
        else:
            self._loss_samples = []
        self._heat_rate_samples = stored.get("heat_rate_samples", [])
        self._lag_samples = stored.get("startup_lag_samples", [])
        self._mixed_at = self._stored_reading(stored, "mixed")
        raw_curve = stored.get("heat_rate_by_temp", {})
        # Bucket keys are floats, so they persist as str(25.0) == "25.0" — int()
        # raises ValueError on that, which async_setup_entry turns into a permanent
        # ConfigEntryNotReady retry loop. Parse as float; int and float keys hash
        # equal in Python, so existing "25"-style keys keep working too.
        # Also drop samples below the current floor. The old 0.5 °C/h bound let
        # throttled and coasting intervals into the curve, and a rolling window of
        # five keeps them influencing estimates for days after the bound is raised.
        self._heat_rate_by_temp = {
            bucket: kept
            for bucket, kept in (
                (float(k), [r for r in v if r >= HEAT_RATE_SAMPLE_MIN_RATE])
                for k, v in raw_curve.items()
            )
            if kept
        }
        raw_ll = stored.get("last_legionella_run")
        self._last_legionella_run = datetime.fromisoformat(raw_ll) if raw_ll else None
        self._legionella_active = stored.get("legionella_active", False)
        raw_ls = stored.get("legionella_start")
        self._legionella_start = datetime.fromisoformat(raw_ls) if raw_ls else None
        raw_lp = stored.get("last_pump_run")
        self._last_pump_run = datetime.fromisoformat(raw_lp) if raw_lp else None
        raw_abs = stored.get("absence_start")
        self._absence_start = datetime.fromisoformat(raw_abs) if raw_abs else None
        self._vacation_manual = stored.get("vacation_manual", False)
        self._vacation_active = stored.get("vacation_active", self._vacation_manual)
        self._monthly_kwh = stored.get("monthly_kwh", 0.0)
        self._monthly_cost = stored.get("monthly_cost", 0.0)
        self._monthly_month = stored.get("monthly_month", datetime.now().month)
        self._yearly_kwh = stored.get("yearly_kwh", 0.0)
        self._yearly_cost = stored.get("yearly_cost", 0.0)
        self._yearly_year = stored.get("yearly_year", datetime.now().year)
        self._monthly_thermal_kwh = stored.get("monthly_thermal_kwh", 0.0)
        self._monthly_heating_kwh = stored.get("monthly_heating_kwh", 0.0)
        self._yearly_thermal_kwh = stored.get("yearly_thermal_kwh", 0.0)
        self._yearly_heating_kwh = stored.get("yearly_heating_kwh", 0.0)
        # 1.2.87/1.2.88 booked hot-water draw-offs during a session as negative
        # heat. The month counter is the only span known to be free of one, so the
        # year restarts from it once instead of carrying the error to December.
        if not stored.get("period_cop_draw_off_fix", False):
            self._yearly_thermal_kwh = self._monthly_thermal_kwh
            self._yearly_heating_kwh = self._monthly_heating_kwh
        self._month_start_meter = stored.get("month_start_meter")
        self._year_start_meter = stored.get("year_start_meter")
        self._last_session = stored.get("last_session", {})
        # Bridges a sensor that drops out, not one taken out of the settings.
        self._last_price_eur = stored.get("last_price_eur") if self.cfg.get(CONF_DYNAMIC_PRICE_SENSOR) else None
        self._session_start_temp = stored.get("session_start_temp")
        self._meter_last = stored.get("meter_last")
        if self._meter_last is None and self._month_start_meter is not None:
            self._meter_last = self._month_start_meter + self._monthly_kwh
        self._manual_heat = stored.get("manual_heat", False)
        self._manual_heat_since = self._stored_time(stored, "manual_heat_since")
        # A session in progress carries on: without its mode it would count as a
        # new start, and a tank that is nearly warm does not qualify for one. If
        # the pump was switched off meanwhile, _sync_switch_state ends it.
        if stored.get("heating", False):
            self._heating = True
            self._active_mode = stored.get("active_mode", MODE_IDLE)
            self._applied_mode = stored.get("applied_mode", MODE_IDLE)
            self._session_start = self._stored_time(stored, "session_start")
            self._session_start_meter = stored.get("session_start_meter")
            self._session_target_temp = stored.get("session_target_temp")
            self._session_notified = stored.get("session_notified", False)
            self._emergency_shower = self._stored_time(stored, "emergency_shower")
            # Missing for a session started before the lag was learned: not measured.
            self._session_rise_seen = stored.get("session_rise_seen", True)
            self._session_mixed = stored.get("session_mixed", False)
            self._cold_from = self._stored_reading(stored, "session_cold")

        opts = self.entry.options
        self.solar_mode_enabled = stored.get("solar_mode_enabled", opts.get(OPT_SOLAR_MODE_ENABLED, True))
        self.price_mode_enabled = stored.get("price_mode_enabled", opts.get(OPT_PRICE_MODE_ENABLED, True))
        self.boost_mode_enabled = stored.get("boost_mode_enabled", opts.get(OPT_BOOST_MODE_ENABLED, True))
        self.legionella_mode_enabled = stored.get("legionella_mode_enabled", opts.get(OPT_LEGIONELLA_MODE_ENABLED, True))
        self.vacation_mode_enabled = stored.get("vacation_mode_enabled", False)

        # Every field above parsed without raising — persisting is now safe.
        self._store_loaded = True

    @staticmethod
    def _stored_time(stored: dict, key: str) -> datetime | None:
        raw = stored.get(key)
        return datetime.fromisoformat(raw) if raw else None

    @classmethod
    def _stored_reading(cls, stored: dict, name: str) -> tuple[datetime, float] | None:
        """A temperature and when it was read, saved as <name>_since and <name>_temp."""
        since, temp = cls._stored_time(stored, f"{name}_since"), stored.get(f"{name}_temp")
        return (since, temp) if since and temp is not None else None

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self._save_state()
        # A tick still in flight must not overwrite what a new coordinator saves.
        self._stopped = True

    async def _save_state(self) -> None:
        if self._stopped:
            return
        if not self._store_loaded:
            # async_setup aborted part-way, so most attributes still hold their
            # __init__ defaults. Writing them would replace months of accumulated
            # totals and the learned heat-rate curve with empty values.
            _LOGGER.warning(
                "DHW: opslaan overgeslagen — laden van %s is niet voltooid, "
                "wegschrijven zou opgeslagen tellers en curve wissen",
                STORAGE_KEY,
            )
            return
        await self._store.async_save(
            {
                "storage_version": 3,
                "heat_up_samples": self._heat_up_samples[-HEAT_UP_SAMPLE_SIZE:],
                "cop_sessions": self._cop_sessions[-HEAT_UP_SAMPLE_SIZE:],
                "loss_samples": self._loss_samples[-HEAT_UP_SAMPLE_SIZE:],
                "heat_rate_samples": self._heat_rate_samples[-HEAT_UP_SAMPLE_SIZE:],
                "startup_lag_samples": self._lag_samples[-HEAT_UP_SAMPLE_SIZE:],
                "heat_rate_by_temp": {str(k): v for k, v in self._heat_rate_by_temp.items()},
                "last_legionella_run": self._last_legionella_run.isoformat() if self._last_legionella_run else None,
                "legionella_active": self._legionella_active,
                "legionella_start": self._legionella_start.isoformat() if self._legionella_start else None,
                "last_pump_run": self._last_pump_run.isoformat() if self._last_pump_run else None,
                "absence_start": self._absence_start.isoformat() if self._absence_start else None,
                "vacation_manual": self._vacation_manual,
                "solar_mode_enabled": self.solar_mode_enabled,
                "price_mode_enabled": self.price_mode_enabled,
                "boost_mode_enabled": self.boost_mode_enabled,
                "legionella_mode_enabled": self.legionella_mode_enabled,
                "vacation_mode_enabled": self.vacation_mode_enabled,
                "monthly_kwh": self._monthly_kwh,
                "monthly_cost": self._monthly_cost,
                "monthly_month": self._monthly_month,
                "yearly_kwh": self._yearly_kwh,
                "yearly_cost": self._yearly_cost,
                "yearly_year": self._yearly_year,
                "monthly_thermal_kwh": self._monthly_thermal_kwh,
                "monthly_heating_kwh": self._monthly_heating_kwh,
                "yearly_thermal_kwh": self._yearly_thermal_kwh,
                "yearly_heating_kwh": self._yearly_heating_kwh,
                "period_cop_draw_off_fix": True,
                "month_start_meter": self._month_start_meter,
                "year_start_meter": self._year_start_meter,
                "last_session": self._last_session,
                "last_price_eur": self._last_price_eur,
                "session_start_temp": self._session_start_temp,
                "meter_last": self._meter_last,
                "manual_heat": self._manual_heat,
                "manual_heat_since": self._manual_heat_since.isoformat() if self._manual_heat_since else None,
                "heating": self._heating,
                "active_mode": self._active_mode,
                "applied_mode": self._applied_mode,
                "session_start": self._session_start.isoformat() if self._session_start else None,
                "session_start_meter": self._session_start_meter,
                "session_target_temp": self._session_target_temp,
                "session_notified": self._session_notified,
                "emergency_shower": self._emergency_shower.isoformat() if self._emergency_shower else None,
                "session_rise_seen": self._session_rise_seen,
                "session_mixed": self._session_mixed,
                "session_cold_since": self._cold_from[0].isoformat() if self._cold_from else None,
                "session_cold_temp": self._cold_from[1] if self._cold_from else None,
                "mixed_since": self._mixed_at[0].isoformat() if self._mixed_at else None,
                "mixed_temp": self._mixed_at[1] if self._mixed_at else None,
                "vacation_active": self._vacation_active,
            }
        )

    # ------------------------------------------------------------------
    # Options / config helpers
    # ------------------------------------------------------------------

    def _opt(self, key: str, default):
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    def _effective_hysteresis(self) -> float:
        """Dead band for heating decisions: max of built-in hysteresis and boiler setpoint offset.

        Some boilers won't activate unless temp is at least N °C below setpoint.
        Setting boiler_setpoint_offset to that value prevents futile on-commands.
        """
        offset = float(self._opt(OPT_BOILER_SETPOINT_OFFSET, DEFAULT_BOILER_SETPOINT_OFFSET))
        return max(TEMP_HYSTERESIS, offset)

    def _wants_heat(self, boiler_temp: float | None, target_temp: float, mode: str) -> bool:
        """Whether a temperature-driven mode should heat: start below the dead band, then finish.

        The setpoint offset only says when the boiler will respond to a start. A
        running session continues to the target, otherwise a mode aiming for 55 °C
        with an offset of 5 stops at 50 °C. Without a reading nothing new starts,
        and a running session is left alone.
        """
        running = self._heating and self._active_mode == mode
        if boiler_temp is None:
            return running
        margin = TEMP_HYSTERESIS if running else self._effective_hysteresis()
        return boiler_temp < target_temp - margin

    @property
    def cfg(self):
        return {**self.entry.data, **self.entry.options}

    # ------------------------------------------------------------------
    # Sensor reading helpers
    # ------------------------------------------------------------------

    def _state_float(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable", ""):
            return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None

    def _state_watts(self, entity_id: str | None) -> float | None:
        """Read a power sensor and convert kW → W automatically."""
        value = self._state_float(entity_id)
        if value is None:
            return None
        state = self.hass.states.get(entity_id)
        uom = (state.attributes.get("unit_of_measurement") or "").lower()
        if uom in ("kw", "kilowatt", "kilowatts"):
            value *= 1000
        return value

    def _state_bool(self, entity_id: str | None) -> bool | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable", ""):
            # Not the same as off. A heat pump switch that drops out must not end
            # the session, and a presence sensor that drops out is not someone leaving.
            return None
        return state.state in ("on", "home", "true", "True")

    async def _refresh_sunny_forecast(self, now: datetime) -> None:
        """Cache whether the coming daylight looks sunny, for predictive heating.

        Until noon that is today, after noon tomorrow. Always taking tomorrow
        skipped the day about to start from midnight on, right when the cheap
        night hours are decided.

        The daily forecast used to live in the weather entity's `forecast`
        attribute. Home Assistant removed that attribute, so reading it there
        always produced an empty list and predictive heating silently never
        skipped a thing — it looked enabled but could not fire. The forecast now
        comes from the weather.get_forecasts service, which is async and cannot
        be awaited from inside the mode decision, hence the cache.
        """
        entity_id = self.cfg.get(CONF_WEATHER_ENTITY)
        if not entity_id:
            self._sunny_ahead = False
            return
        if (
            self._weather_checked is not None
            and (now - self._weather_checked).total_seconds() < WEATHER_REFRESH_MINUTES * 60
        ):
            return
        self._weather_checked = now

        try:
            response = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                {"type": "daily"},
                target={"entity_id": entity_id},
                blocking=True,
                return_response=True,
            )
        except HomeAssistantError as err:
            _LOGGER.debug(
                "DHW: weersverwachting van %s ophalen mislukt: %s", entity_id, err
            )
            return

        forecast = (response or {}).get(entity_id, {}).get("forecast", [])
        coming_day = (now + timedelta(hours=12)).date()
        for entry in forecast:
            try:
                entry_time = self._parse_iso(entry.get("datetime", ""))
            except (ValueError, TypeError):
                continue
            if entry_time.tzinfo is not None:
                # Local midnight is often given in UTC, which is the day before.
                entry_time = entry_time.astimezone(now.tzinfo)
            if entry_time.date() == coming_day:
                self._sunny_ahead = entry.get("condition", "") in SUNNY_CONDITIONS
                _LOGGER.debug(
                    "DHW: %s %s → zonnig=%s",
                    coming_day, entry.get("condition", "?"), self._sunny_ahead,
                )
                return
        self._sunny_ahead = False

    # ------------------------------------------------------------------
    # Core update loop
    # ------------------------------------------------------------------

    async def _async_update_data(self) -> dict[str, Any]:
        now = dt_util.now()

        boiler_temp, power_w, meter_kwh, surplus_w, price_eur, outside_temp, present = (
            self._read_sensors()
        )
        if price_eur is not None:
            self._last_price_eur = price_eur
        ambient_temp = self._ambient_temp(outside_temp)
        meter_kwh = self._usable_meter(meter_kwh, now)
        self._init_meter_baselines(meter_kwh)
        self._sync_switch_state(now, boiler_temp, meter_kwh)
        if not self._heating:
            self._watch_for_draw_off(now, boiler_temp, ambient_temp)
        await self._refresh_sunny_forecast(now)

        desired_mode, desired_temp = self._decide_mode(
            now, boiler_temp, surplus_w, price_eur, present, power_w
        )

        await self._track_session(
            boiler_temp, power_w, price_eur, outside_temp, ambient_temp, meter_kwh, now,
            desired_temp, desired_mode,
        )
        await self._apply_control(desired_mode, desired_temp, boiler_temp, power_w, meter_kwh, now)

        self._energy_meter_prev = meter_kwh
        self._learn_heat_loss(boiler_temp, now, ambient_temp)
        self._learn_heat_rate_curve(boiler_temp, now)
        await self._check_shower_readiness(now, boiler_temp)

        self._next_heating = self._calc_next_heating(now)
        self._planned_slots = self._calc_planned_slots(now)

        self._handle_period_resets(meter_kwh, now)
        await self._save_state()

        return self._build_data_dict(
            boiler_temp, power_w, surplus_w, price_eur, outside_temp,
            desired_mode, desired_temp, meter_kwh,
        )

    def _read_sensors(self) -> tuple:
        """Read all HA sensor states and return them as a tuple."""
        return (
            self._state_float(self.cfg.get(CONF_BOILER_TEMP_SENSOR)),
            self._state_watts(self.cfg.get(CONF_POWER_SENSOR)),
            self._state_float(self.cfg.get(CONF_ENERGY_METER_SENSOR)),
            self._state_watts(self.cfg.get(CONF_PV_SURPLUS_SENSOR)),
            self._state_float(self.cfg.get(CONF_DYNAMIC_PRICE_SENSOR)),
            self._state_float(self.cfg.get(CONF_OUTSIDE_TEMP_SENSOR)),
            self._state_bool(self.cfg.get(CONF_PRESENCE_SENSOR)),
        )

    def _ambient_temp(self, outside_temp: float | None) -> float | None:
        """Air temperature around the tank, which is what drives its heat loss.

        A tank in an attic or garage sits well above outside temperature and does
        not follow it (warm attic on a cold night), so a room sensor is preferred.
        """
        room = self._state_float(self.cfg.get(CONF_AMBIENT_TEMP_SENSOR))
        return room if room is not None else outside_temp

    def _usable_meter(self, meter_kwh: float | None, now: datetime) -> float | None:
        """Return the meter reading, or None while the meter reads lower than before.

        A Zigbee plug reports 0 kWh while it boots. Passing that on made the month
        and year totals negative, and a drop followed by the real reading counts
        as fresh consumption in the energy statistics. A reading that stays lower
        is a replaced or reset meter: the baselines then move along, so the totals
        carry on. Zero is never accepted as such, because nothing is lost by
        waiting until the new meter has counted something.
        """
        if meter_kwh is None:
            return None
        last = self._meter_last
        if last is None or meter_kwh >= last - METER_DIP_TOLERANCE_KWH:
            self._meter_last = meter_kwh
            self._meter_low_since = None
            return meter_kwh
        if meter_kwh <= 0:
            self._meter_low_since = None
            return None
        if self._meter_low_since is None:
            self._meter_low_since = now
        if (now - self._meter_low_since).total_seconds() < METER_RESET_CONFIRM_MINUTES * 60:
            return None
        _LOGGER.warning(
            "DHW: energiemeter staat blijvend lager (%.2f → %.2f kWh), totalen tellen door vanaf de nieuwe stand",
            last, meter_kwh,
        )
        for attr in ("_month_start_meter", "_year_start_meter", "_session_start_meter"):
            start = getattr(self, attr)
            if start is not None:
                setattr(self, attr, start + meter_kwh - last)
        self._meter_last = meter_kwh
        self._meter_low_since = None
        return meter_kwh

    def _init_meter_baselines(self, meter_kwh: float | None) -> None:
        """Set month/year meter baselines on first reading.

        Reconstructs from stored accumulated kWh when the start value is missing
        (first run or store corruption) to avoid resetting the running total.
        """
        if meter_kwh is None:
            return
        for label, start_attr, total_attr in (
            ("maand", "_month_start_meter", "_monthly_kwh"),
            ("jaar", "_year_start_meter", "_yearly_kwh"),
        ):
            if getattr(self, start_attr) is not None:
                continue
            total = getattr(self, total_attr)
            if total > 0:
                # Accumulated total known: derive the baseline so it is preserved.
                setattr(self, start_attr, meter_kwh - total)
                continue
            # No baseline and no total. On a fresh install that is simply the
            # starting point. On an existing install it means the stored value was
            # lost, and adopting the current reading silently discards the running
            # total — which is exactly how a whole year of kWh went missing once.
            if self._store_existed:
                _LOGGER.warning(
                    "DHW: %sbasislijn ontbreekt terwijl er wel een opgeslagen status is; "
                    "%stotaal begint opnieuw vanaf meterstand %.2f kWh. Zet "
                    "%s terug in %s om het oude totaal te herstellen.",
                    label, label, meter_kwh, start_attr.lstrip("_"), STORAGE_KEY,
                )
            setattr(self, start_attr, meter_kwh)

    def _sync_switch_state(
        self, now: datetime, boiler_temp: float | None, meter_kwh: float | None
    ) -> None:
        """Sync self._heating with the actual hardware switch state.

        Detects external changes (defrost, manual override, power loss) and
        sets the anti-short-cycle timer so the coordinator doesn't immediately
        counter the external action.
        """
        hp_switch = self.cfg.get(CONF_HEATPUMP_SWITCH)
        if not hp_switch:
            return
        actual_on = self._state_bool(hp_switch)
        if actual_on is not None and actual_on != self._heating:
            _LOGGER.info(
                "DHW: warmtepomp schakelaar extern gewijzigd naar %s — sync state",
                "aan" if actual_on else "uit",
            )
            self._heating = actual_on
            self._last_switch_time = now
            # Switched on from outside: a session of its own. A session that is
            # still running after a restart is restored with `heating` and never
            # gets here. Carrying on with the last one, which is never cleared,
            # booked a heat-up of 2928 minutes and its COP figures.
            if actual_on:
                self._begin_session(now, boiler_temp, meter_kwh, None)
            if not actual_on:
                self._applied_mode = MODE_IDLE
                self._remember_stirred_tank(now, boiler_temp)

    def _begin_session(
        self,
        now: datetime,
        boiler_temp: float | None,
        meter_kwh: float | None,
        target_temp: float | None,
    ) -> None:
        """Start tracking a heating session from this moment."""
        self._session_start = now
        self._session_start_temp = boiler_temp
        self._session_start_meter = meter_kwh
        self._energy_meter_prev = meter_kwh
        self._last_session = {"running_kwh": 0.0, "running_cost": 0.0, "thermal_kwh": 0.0}
        self._session_notified = False
        self._session_target_temp = target_temp
        self._thermal_ref_temp = boiler_temp
        self._draw_off = False
        self._cold_from = (now, boiler_temp) if boiler_temp is not None else None
        # Water the pump has just stirred moves the sensor within minutes: no
        # start-up time to plan for, and none to learn from.
        self._session_mixed = self._mixed_at is not None
        self._session_rise_seen = self._session_mixed

    def _remember_stirred_tank(self, now: datetime, boiler_temp: float | None) -> None:
        """At a stop: whether this session leaves the tank stirred, and at what temperature."""
        stirred = self._session_mixed and boiler_temp is not None
        self._mixed_at = (now, boiler_temp) if stirred else None
        self._recent_temps = []

    def _watch_for_draw_off(
        self, now: datetime, boiler_temp: float | None, ambient_temp: float | None
    ) -> None:
        """Forget the stirred tank once water has been drawn off.

        A quick fall is a draw-off whatever the tank is thought to lose. Smaller ones
        show once it has lost more since the stop than standing losses explain.
        """
        if self._mixed_at is None or boiler_temp is None:
            return
        window = timedelta(minutes=DRAW_OFF_WINDOW_MINUTES)
        self._recent_temps = [(at, temp) for at, temp in self._recent_temps if now - at <= window]
        self._recent_temps.append((now, boiler_temp))
        quick_fall = max(temp for _, temp in self._recent_temps) - boiler_temp
        since, left_at = self._mixed_at
        hours = max(0.0, (now - since).total_seconds() / 3600)
        expected = self._loss_rate_at(boiler_temp, ambient_temp) * hours
        if quick_fall > DRAW_OFF_DROP_C or boiler_temp < left_at - expected - DRAW_OFF_DROP_C:
            self._mixed_at = None

    def _handle_period_resets(self, meter_kwh: float | None, now: datetime) -> None:
        """Reset monthly/yearly accumulators on rollover and sync kWh with the live meter."""
        rollover_meter = meter_kwh if meter_kwh is not None else self._meter_last
        if now.month != self._monthly_month:
            _LOGGER.debug(
                "DHW: maandelijkse reset (opgeslagen maand=%s, huidige maand=%s, kosten voor reset=%.3f)",
                self._monthly_month, now.month, self._monthly_cost,
            )
            self._monthly_kwh = 0.0
            self._monthly_cost = 0.0
            self._monthly_thermal_kwh = 0.0
            self._monthly_heating_kwh = 0.0
            self._monthly_month = now.month
            self._month_start_meter = rollover_meter
        if now.year != self._yearly_year:
            _LOGGER.debug(
                "DHW: jaarlijkse reset (opgeslagen jaar=%s, huidig jaar=%s, kosten voor reset=%.3f)",
                self._yearly_year, now.year, self._yearly_cost,
            )
            self._yearly_kwh = 0.0
            self._yearly_cost = 0.0
            self._yearly_thermal_kwh = 0.0
            self._yearly_heating_kwh = 0.0
            self._yearly_year = now.year
            self._year_start_meter = rollover_meter

        if meter_kwh is not None:
            if self._month_start_meter is not None:
                self._monthly_kwh = max(0.0, meter_kwh - self._month_start_meter)
            if self._year_start_meter is not None:
                self._yearly_kwh = max(0.0, meter_kwh - self._year_start_meter)

    @staticmethod
    def _period_cop(thermal_kwh: float, heating_kwh: float) -> float | None:
        """Energy-weighted COP over a period: a long heat-up counts for more than a top-up."""
        if heating_kwh < MIN_PERIOD_COP_KWH:
            return None
        return round(max(0.0, thermal_kwh) / heating_kwh, 2)

    def _build_data_dict(
        self,
        boiler_temp: float | None,
        power_w: float | None,
        surplus_w: float | None,
        price_eur: float | None,
        outside_temp: float | None,
        desired_mode: str,
        desired_temp: float,
        meter_kwh: float | None,
    ) -> dict[str, Any]:
        """Build the data dictionary returned to HA sensor/switch entities."""
        curve_rates, curve_counts = self._curve_summary()
        return {
            "boiler_temp": boiler_temp,
            "power_w": power_w,
            "surplus_w": surplus_w,
            "price_eur": price_eur,
            "outside_temp": outside_temp,
            "active_mode": self._active_mode,
            "heating": self._heating,
            "session_kwh": (
                round(meter_kwh - self._session_start_meter, 3)
                if meter_kwh is not None and self._session_start_meter is not None and self._heating
                else self._last_session.get("kwh", 0.0)
            ),
            "session_cost": self._last_session.get("cost", 0.0),
            "session_cop": self._last_session.get("cop"),
            "avg_cop": self._period_cop(
                sum(t for t, _ in self._cop_sessions), sum(e for _, e in self._cop_sessions)
            ),
            "next_heating": self._next_heating.isoformat() if self._next_heating else None,
            "planned_heating_slots": self._planned_slots,
            "heat_up_duration_min": round(mean(self._heat_up_samples)) if self._heat_up_samples else None,
            "startup_lag_min": round(median(self._lag_samples)) if self._lag_samples else None,
            "startup_lag_samples": len(self._lag_samples),
            "monthly_kwh": (
                round(meter_kwh - self._month_start_meter, 3)
                if meter_kwh is not None and self._month_start_meter is not None
                else round(self._monthly_kwh, 3)
            ),
            "monthly_cost": round(self._monthly_cost, 2),
            "yearly_kwh": (
                round(meter_kwh - self._year_start_meter, 3)
                if meter_kwh is not None and self._year_start_meter is not None
                else round(self._yearly_kwh, 3)
            ),
            "yearly_cost": round(self._yearly_cost, 2),
            "monthly_cop": self._period_cop(self._monthly_thermal_kwh, self._monthly_heating_kwh),
            "monthly_thermal_kwh": round(self._monthly_thermal_kwh, 2),
            "monthly_heating_kwh": round(self._monthly_heating_kwh, 2),
            "yearly_cop": self._period_cop(self._yearly_thermal_kwh, self._yearly_heating_kwh),
            "yearly_thermal_kwh": round(self._yearly_thermal_kwh, 2),
            "yearly_heating_kwh": round(self._yearly_heating_kwh, 2),
            "learned_loss_rate": round(self._loss_rate_at(
                float(self._opt(OPT_NORMAL_TEMP, DEFAULT_NORMAL_TEMP)), self._ambient_temp(outside_temp)
            ), 2) if self._loss_samples else None,
            "learned_heat_rate": self._current_heat_rate(boiler_temp),
            "heat_rate_curve": curve_rates,
            "heat_rate_samples_per_bucket": curve_counts,
            "heat_rate_current_bucket": (
                int(self._bucket_for(boiler_temp)) if boiler_temp is not None else None
            ),
            "heat_rate_to_target": self._rate_to_target(boiler_temp, desired_temp),
            "heat_rate_session_average": (
                round(mean(self._heat_rate_samples), 1) if self._heat_rate_samples else None
            ),
            "status_text": self._build_status_text(
                boiler_temp, surplus_w, price_eur, outside_temp, desired_temp
            ),
        }

    def _learn_heat_loss(self, boiler_temp: float | None, now: datetime, ambient_temp: float | None) -> None:
        """Measure normalised heat loss coefficient k (°C/h per °C ΔT above ambient).

        Storing k instead of a raw °C/h rate corrects for the temperature dependency
        of heat loss (Newton's law of cooling): loss ∝ (T_water − T_ambient).

        Only a stirred tank shows its standing loss. After a draw-off the cold water
        below the sensor creeps up: the reading fell 0.6-0.7 °C/h for hours while the
        tank lost about 0.2, and the learned loss went from 0.38 to 1.04 °C/h in one
        night. So learning waits for a stop that left the tank stirred, and for the
        settling after it (LOSS_SETTLE_MINUTES). A window runs from one step down of
        the reading to the step LOSS_WINDOW_DROP_C lower, and counts once the tank
        is still stirred LOSS_CONFIRM_MINUTES later.
        """
        if self._heating or self._mixed_at is None:
            self._loss_window_temp = None
            self._loss_window_start = None
            self._loss_pending = None
            return
        if boiler_temp is None:
            # Sensor temporarily unavailable — keep the window so a brief network
            # blip doesn't discard hours of measurement.
            return
        if self._loss_pending and now - self._loss_pending[0] >= timedelta(minutes=LOSS_CONFIRM_MINUTES):
            self._loss_samples.append(self._loss_pending[1])
            del self._loss_samples[:-HEAT_UP_SAMPLE_SIZE]
            self._loss_pending = None
        if now - self._mixed_at[0] < timedelta(minutes=LOSS_SETTLE_MINUTES):
            return
        if self._loss_window_temp is None:
            self._loss_window_temp = boiler_temp
            return
        if self._loss_window_start is None:
            if boiler_temp < self._loss_window_temp:
                self._loss_window_temp = boiler_temp
                self._loss_window_start = now
            return
        # The sensor reports float32 values such as 49.2999992370605.
        drop = round(self._loss_window_temp - boiler_temp, 2)
        if drop < LOSS_WINDOW_DROP_C:
            return
        hours = (now - self._loss_window_start).total_seconds() / 3600
        ambient = ambient_temp if ambient_temp is not None else DEFAULT_AMBIENT_TEMP
        delta_t = (self._loss_window_temp + boiler_temp) / 2 - ambient
        if delta_t > 5.0:  # only normalise when ΔT is meaningful
            k = drop / hours / delta_t  # °C/h per °C ΔT
            if 0.001 <= k <= 0.15:  # sanity: ~0.007 measured on a 200 L tank in an attic
                self._loss_pending = (now, k)
        self._loss_window_temp = boiler_temp
        self._loss_window_start = now

    def _learn_heat_rate_curve(self, boiler_temp: float | None, now: datetime) -> None:
        """Measure heating rate (°C/h) as a function of water temperature.

        A heat pump's output falls as the tank approaches setpoint (lower COP
        at higher condensing temperature), so a single flat average rate
        understates how fast it heats from cold and overstates how fast it
        heats near the target — which in turn overstates how many "cheap
        hours" are needed and pulls price-mode heating into more expensive
        hours than necessary. Bucketing measured rates by temperature and
        integrating over them (see `_estimate_heatup_hours`) captures the
        curve instead.
        """
        if not self._heating:
            # Pump stopped: invalidate baseline so the next session starts fresh.
            self._last_heat_rate_temp = None
            self._last_heat_rate_time = None
            return
        if boiler_temp is None:
            # Sensor temporarily unavailable — preserve the baseline so a
            # brief blip doesn't discard the in-progress measurement.
            return

        if self._last_heat_rate_temp is None:
            self._last_heat_rate_temp = boiler_temp
            self._last_heat_rate_time = now
            return

        elapsed_hours = (now - self._last_heat_rate_time).total_seconds() / 3600
        if elapsed_hours >= HEAT_RATE_SAMPLE_MIN_HOURS:
            rise = boiler_temp - self._last_heat_rate_temp
            if rise > 0:
                rate = rise / elapsed_hours  # °C/h over this interval
                if HEAT_RATE_SAMPLE_MIN_RATE <= rate <= 50.0:  # sanity bounds
                    avg_temp = (self._last_heat_rate_temp + boiler_temp) / 2
                    bucket = int(avg_temp // HEAT_RATE_BUCKET_SIZE_C) * HEAT_RATE_BUCKET_SIZE_C
                    samples = self._heat_rate_by_temp.setdefault(bucket, [])
                    samples.append(rate)
                    if len(samples) > HEAT_RATE_BUCKET_SAMPLE_SIZE:
                        samples.pop(0)
            self._last_heat_rate_temp = boiler_temp
            self._last_heat_rate_time = now

    def _estimate_heatup_hours(self, start_temp: float, target_temp: float) -> float:
        """Integrate the learned temperature-dependent heat-rate curve.

        Steps through the range in HEAT_RATE_BUCKET_SIZE_C increments, using
        the measured rate for whichever bucket each step falls in. Buckets
        without direct measurements fall back to the overall learned average,
        or a conservative flat default if nothing has been learned yet.
        """
        if self._heat_rate_by_temp:
            all_samples = [s for samples in self._heat_rate_by_temp.values() for s in samples]
            overall_fallback = mean(all_samples)
        elif self._heat_rate_samples:
            overall_fallback = mean(self._heat_rate_samples)
        else:
            overall_fallback = DEFAULT_HEAT_RATE

        hours = 0.0
        temp = start_temp
        while temp < target_temp - 1e-6:
            step = min(HEAT_RATE_BUCKET_SIZE_C, target_temp - temp)
            bucket = int((temp + step / 2) // HEAT_RATE_BUCKET_SIZE_C) * HEAT_RATE_BUCKET_SIZE_C
            samples = self._heat_rate_by_temp.get(bucket)
            rate = mean(samples) if samples else overall_fallback
            hours += step / max(rate, 0.1)
            temp += step
        return hours

    def _startup_lag_minutes(self, now: datetime, running: bool) -> float:
        """Minutes the tank sensor stays put once the pump is on: the learned median.

        The compressor runs from the first minute, but it heats the cold water at
        the bottom of the tank first, so after a draw-off the sensor shows nothing
        for most of an hour. Planned from the heat-rate curve alone, sessions ran
        up to 2.6 times as long as planned and a shower could end up too cold.
        A running session only has what is left of it, and none once it rose.

        Just after a stop the tank is still stirred and a start shows within
        minutes. Counting the lag there too made a stop followed by a restart look
        cheaper than the plan the pump had just stopped for, so it went back on five
        minutes later. So the lag only counts once water has been drawn off; that
        hours of standing still bring part of it back is not planned for yet.
        """
        if not self._lag_samples:
            return 0.0
        lag = median(self._lag_samples)
        if not running:
            return lag if self._mixed_at is None else 0.0
        if self._session_rise_seen or self._session_start is None:
            return 0.0
        return max(0.0, lag - (now - self._session_start).total_seconds() / 60)

    def _watch_for_heat(self, boiler_temp: float, now: datetime) -> None:
        """Follow when this session's heat reaches the sensor, from the start and after a draw-off.

        Until the reading has risen STARTUP_LAG_RISE_C the pump is heating the cold
        water below the sensor. A draw-off puts it there, but so do hours of standing
        still: after 2.5 to 23 hours the reading took 17 to 57 minutes to rise. A
        first rise without a draw-off on the way is what the start-up lag is learned
        from.
        """
        # Every further fall starts the wait again. A reading that stands still does
        # not, or a pump that fails after a shower would never reach the limit below.
        if self._draw_off and (self._cold_from is None or boiler_temp < self._cold_from[1]):
            self._cold_from = (now, boiler_temp)
            self._session_mixed = False
            self._session_rise_seen = True
        if self._cold_from is None:
            return
        since, cold_temp = self._cold_from
        elapsed = (now - since).total_seconds() / 60
        if boiler_temp >= cold_temp + STARTUP_LAG_RISE_C:
            self._cold_from = None
            self._session_mixed = True
            if not self._session_rise_seen:
                self._session_rise_seen = True
                self._lag_samples.append(round(elapsed, 1))
                del self._lag_samples[:-HEAT_UP_SAMPLE_SIZE]
        elif elapsed > STARTUP_LAG_MAX_MINUTES:
            # No start-up time takes this long: from here on it is a pump that does
            # not warm the tank, and the COP has to show that.
            self._cold_from = None
            self._draw_off = False
            self._session_rise_seen = True

    def _heat_up_minutes(self, boiler_temp: float | None, target_temp: float) -> float:
        """Minutes needed to reach target_temp from the current tank temperature.

        Deadline planning must scale with how cold the tank actually is. The old
        `mean(self._heat_up_samples)` mixed cold starts with near-target top-ups
        into one flat number, so a tank at 25 °C and a tank at 50 °C were both
        planned as if they needed the same time. Falls back to that session
        average only when the tank temperature is unknown.
        """
        if boiler_temp is None:
            return mean(self._heat_up_samples) if self._heat_up_samples else 60.0
        if boiler_temp >= target_temp - TEMP_HYSTERESIS:
            return 0.0
        return self._estimate_heatup_hours(boiler_temp, target_temp) * 60.0

    def _bucket_for(self, temp: float) -> float:
        """Bucket floor for a water temperature, matching the learning code."""
        return int(temp // HEAT_RATE_BUCKET_SIZE_C) * HEAT_RATE_BUCKET_SIZE_C

    def _current_heat_rate(self, boiler_temp: float | None) -> float | None:
        """Learned heating rate (°C/h) for the band the tank is in right now.

        Reports what the pump actually achieves at this water temperature. The
        old session average divided the temperature rise by wall-clock session
        length, so every pause waiting for solar surplus or the anti-cycle timer
        counted as heating time and pushed the figure far below reality.
        """
        if boiler_temp is not None:
            samples = self._heat_rate_by_temp.get(self._bucket_for(boiler_temp))
            if samples:
                return round(mean(samples), 1)
        all_samples = [r for v in self._heat_rate_by_temp.values() for r in v]
        if all_samples:
            return round(mean(all_samples), 1)
        if self._heat_rate_samples:
            return round(mean(self._heat_rate_samples), 1)
        return None

    def _rate_to_target(self, boiler_temp: float | None, target_temp: float) -> float | None:
        """Average °C/h the curve implies for the remaining heat-up to target."""
        if boiler_temp is None or boiler_temp >= target_temp - TEMP_HYSTERESIS:
            return None
        hours = self._estimate_heatup_hours(boiler_temp, target_temp)
        if hours <= 0:
            return None
        return round((target_temp - boiler_temp) / hours, 1)

    def _curve_summary(self) -> tuple[dict[str, float], dict[str, int]]:
        """Learned curve and per-bucket sample counts, keyed by bucket floor."""
        curve: dict[str, float] = {}
        counts: dict[str, int] = {}
        for bucket, samples in sorted(self._heat_rate_by_temp.items()):
            if not samples:
                continue
            key = str(int(bucket))
            curve[key] = round(mean(samples), 1)
            counts[key] = len(samples)
        return curve, counts

    def _loss_rate_at(self, temp: float, ambient_temp: float | None) -> float:
        """Return heat loss rate (°C/h) at given water temperature."""
        ambient = ambient_temp if ambient_temp is not None else DEFAULT_AMBIENT_TEMP
        if self._loss_samples:
            # Every window is the same drop, so the harmonic mean is the total drop
            # over the total time. The sensor needs that: one in four degrees reads
            # twice as fast as the others. The median jumped between those two, 0.24
            # to 0.49 °C/h on a tank that loses 0.30, and the plain mean counts each
            # fast window as much as a slow one that took twice as long.
            k = harmonic_mean(self._loss_samples)
        else:
            # Default k derived from configured flat rate at 55°C reference
            default_rate = float(self._opt(OPT_TANK_LOSS_RATE, DEFAULT_TANK_LOSS_RATE))
            k = default_rate / max(1.0, 55.0 - DEFAULT_AMBIENT_TEMP)
        return k * max(0.0, temp - ambient)

    # ------------------------------------------------------------------
    # Price forecast helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _to_local_hour(dt: datetime, tz) -> datetime:
        """Convert a datetime to local timezone and truncate to the hour."""
        return dt.astimezone(tz).replace(minute=0, second=0, microsecond=0)

    @staticmethod
    def _to_local_slot(dt: datetime, tz, slot_minutes: int) -> datetime:
        """Convert a datetime to local timezone and truncate to the nearest slot boundary."""
        local = dt.astimezone(tz)
        return local.replace(
            minute=(local.minute // slot_minutes) * slot_minutes,
            second=0, microsecond=0,
        )

    @staticmethod
    def _detect_slot_minutes(prices: list[tuple[datetime, float]]) -> int:
        """Detect price resolution (15, 30, or 60 min) from consecutive timestamps."""
        if len(prices) < 2:
            return 60
        intervals = []
        for i in range(min(6, len(prices) - 1)):
            delta = int(round((prices[i + 1][0] - prices[i][0]).total_seconds() / 60))
            if delta > 0:
                intervals.append(delta)
        if not intervals:
            return 60
        median = sorted(intervals)[len(intervals) // 2]
        return median if median in (15, 30, 60) else 60

    @staticmethod
    def _parse_iso(s: str) -> datetime:
        """Parse ISO-8601 string; handles Z suffix and naive datetimes."""
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))

    def _get_forecast_prices(self, now: datetime, hours: int = 24) -> list[tuple[datetime, float]]:
        """Return (hour_dt, price_eur) pairs from the forecast sensor.

        Supported attribute formats:
        - Zonneplan app:      forecast [{datetime, electricity_price (millionths €)}]
        - Zonneplan quarter:  forecast [{start_date, price_tax_included: {amount (1e-7 €)}}]
        - Zonneplan template: prices_today/prices_tomorrow [{time, price}]
        - Nordpool/ENTSOE:    raw_today/raw_tomorrow [{start, value}]
        - Tibber:             prices / price_info [{startsAt, total}]
        - Generic list:       any list attr with {start|time|datetime|startsAt|hour|timestamp,
                                                   price|value|total|amount|price_ct} entries
        """
        entity_id = self.cfg.get(CONF_PRICE_FORECAST_SENSOR) or self.cfg.get(CONF_DYNAMIC_PRICE_SENSOR)
        if not entity_id:
            return []
        state = self.hass.states.get(entity_id)
        if not state:
            return []

        attrs = state.attributes
        raw_entries: list[dict] = []
        fmt_name = "unknown"

        def _load_list(val):
            if isinstance(val, str):
                try:
                    val = json.loads(val)
                except (json.JSONDecodeError, ValueError):
                    return []
            return val if isinstance(val, list) else []

        # ── Zonneplan app: attribute "forecast" [{datetime, electricity_price}] ──
        zp_forecast = _load_list(attrs.get("forecast", []))
        if zp_forecast and isinstance(zp_forecast[0], dict) and "electricity_price" in zp_forecast[0]:
            usable = [
                entry for entry in zp_forecast
                if "datetime" in entry and "electricity_price" in entry
            ]
            divisor = _integer_price_divisor(
                [float(entry["electricity_price"]) for entry in usable]
            )
            for entry in usable:
                raw_entries.append({
                    "time": entry["datetime"],
                    "price": float(entry["electricity_price"]) / divisor,
                })
            fmt_name = f"Zonneplan-app(/{divisor:.0f})"

        # ── Zonneplan app, quarter-hourly: forecast [{start_date, price_tax_included: {amount}}] ──
        elif zp_forecast and isinstance(zp_forecast[0], dict) and "price_tax_included" in zp_forecast[0]:
            for entry in zp_forecast:
                amount = (entry.get("price_tax_included") or {}).get("amount")
                if amount is None or "start_date" not in entry:
                    continue
                raw_entries.append({
                    "time": entry["start_date"],
                    "price": float(amount) / ZONNEPLAN_QUARTER_DIVISOR,
                })
            fmt_name = "Zonneplan-kwartier"

        # ── Zonneplan template: prices_today/prices_tomorrow [{time, price}] ──
        if not raw_entries:
            for key in ("prices_today", "prices_tomorrow"):
                raw_entries.extend(_load_list(attrs.get(key, [])))
            if raw_entries:
                fmt_name = "Zonneplan-template"

        # ── Nordpool / ENTSOE: raw_today/raw_tomorrow [{start, value}] ──
        if not raw_entries:
            for key in ("raw_today", "raw_tomorrow"):
                for entry in _load_list(attrs.get(key, [])):
                    if "start" in entry and "value" in entry:
                        raw_entries.append({"time": entry["start"], "price": entry["value"]})
            if raw_entries:
                fmt_name = "Nordpool"

        # ── Tibber: prices / price_info [{startsAt, total}] ──
        if not raw_entries:
            for key in ("prices", "price_info", "today", "tomorrow"):
                for entry in _load_list(attrs.get(key, [])):
                    if isinstance(entry, dict) and "startsAt" in entry and "total" in entry:
                        raw_entries.append({"time": entry["startsAt"], "price": entry["total"]})
            if raw_entries:
                fmt_name = "Tibber"

        # ── Generic fallback: scan all list attributes for known time/price field names ──
        if not raw_entries:
            TIME_KEYS = ("start", "time", "datetime", "startsAt", "hour", "timestamp", "start_time")
            PRICE_KEYS = ("price", "value", "total", "amount", "price_ct", "electricity_price")
            for attr_key, attr_val in attrs.items():
                entries = _load_list(attr_val)
                if not entries or not isinstance(entries[0], dict):
                    continue
                first = entries[0]
                t_key = next((k for k in TIME_KEYS if k in first), None)
                p_key = next((k for k in PRICE_KEYS if k in first), None)
                if t_key and p_key:
                    multiplier = 1.0
                    if p_key == "electricity_price":
                        multiplier = 1 / _integer_price_divisor([
                            float(e[p_key]) for e in entries if p_key in e
                        ])
                    elif p_key == "price_ct":
                        multiplier = 1 / 100
                    for entry in entries:
                        if t_key in entry and p_key in entry:
                            raw_entries.append({"time": entry[t_key], "price": float(entry[p_key]) * multiplier})
                    fmt_name = f"generic({attr_key}:{t_key}/{p_key})"
                    break

        if not raw_entries:
            _LOGGER.debug("%s: no forecast entries found in sensor %s", DOMAIN, entity_id)
            return []

        _LOGGER.debug("%s: forecast format=%s, raw entries=%d", DOMAIN, fmt_name, len(raw_entries))

        now_hour = now.replace(minute=0, second=0, microsecond=0)
        cutoff = now + timedelta(hours=hours)
        result: list[tuple[datetime, float]] = []
        for entry in raw_entries:
            try:
                t = self._parse_iso(entry.get("time", ""))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=now.tzinfo)
                p = float(entry.get("price", 0))
                if now_hour <= t < cutoff:
                    result.append((t, p))
            except (ValueError, TypeError):
                continue

        _LOGGER.debug("%s: %d entries within window of %dh", DOMAIN, len(result), hours)
        return sorted(result, key=lambda x: x[0])

    def _needed_slots(
        self,
        boiler_temp: float | None,
        target_temp: float,
        slot_minutes: int,
        lag_minutes: float = 0.0,
    ) -> int:
        """Number of price slots needed to reach target_temp: start-up lag plus the curve.

        Uses `_estimate_heatup_hours` (temperature-bucketed rates) rather than
        a single flat average, since heating from cold is measurably faster
        than the final approach to setpoint. Rounded up per slot, so a quarter
        feed reserves 1:15 for a 70 minute heat-up instead of two full hours.
        """
        if boiler_temp is None or boiler_temp >= target_temp - TEMP_HYSTERESIS:
            return 0
        minutes = self._estimate_heatup_hours(boiler_temp, target_temp) * 60 + lag_minutes
        return max(1, math.ceil(round(minutes / slot_minutes, 6)))

    def _upcoming_showers(
        self, now: datetime, schedules: list[dict], normal_temp: float, hours: int = 48
    ) -> list[tuple[datetime, float]]:
        """Return upcoming shower (shower_dt, required_temp) pairs sorted by deadline.

        shower_dt is in UTC. Two datetimes with the same tzinfo subtract as wall
        clock times, so on the night summer or winter time starts the time left
        to a shower was an hour off; with UTC on one side Python subtracts real
        time. Convert back to local time for anything that is displayed.
        """
        upcoming: list[tuple[datetime, float]] = []
        for sched in schedules:
            days = sched.get("days", list(range(7)))
            shower_time = dt_time.fromisoformat(sched.get("time", "07:30"))
            required_temp = float(sched.get("temp", normal_temp))
            for day_offset in range(int(hours / 24) + 2):
                candidate = now + timedelta(days=day_offset)
                if candidate.weekday() not in days:
                    continue
                shower_dt = datetime.combine(
                    candidate.date(), shower_time, tzinfo=now.tzinfo
                ).astimezone(timezone.utc)
                if shower_dt <= now:
                    continue
                if (shower_dt - now).total_seconds() / 3600 > hours:
                    continue
                upcoming.append((shower_dt, required_temp))
        upcoming.sort(key=lambda x: x[0])
        return upcoming

    @staticmethod
    def _select_slots(
        prices: list[tuple[datetime, float]],
        n_slots: int,
        slot_minutes: int,
        consecutive: bool,
        running: bool,
    ) -> list[datetime]:
        """Pick the n cheapest slots from a time-sorted price list.

        Hourly slots are picked purely on price. With shorter slots that would
        scatter single quarters and make the heat pump cycle for a fraction of a
        cent, so every separate start counts as START_PENALTY_EUR extra. `running`
        means the pump is already on in the first slot: continuing is not a start.
        """
        n = min(n_slots, len(prices))
        if n <= 0:
            return []
        step = timedelta(minutes=slot_minutes)

        if consecutive and n > 1:
            # n, not n_slots: with less time left than the heat-up needs, the
            # block is what remains. Asking for more found no block at all, and
            # then the tank was not heated.
            best: list[datetime] = []
            best_cost = float("inf")
            for i in range(len(prices) - n + 1):
                block = prices[i : i + n]
                if any(block[j + 1][0] - block[j][0] != step for j in range(n - 1)):
                    continue
                total = sum(p for _, p in block)
                if total < best_cost:
                    best_cost = total
                    best = [t for t, _ in block]
            if best:
                return best
            # A gap in the feed leaves no block of n: plan as without the option.

        if slot_minutes >= 60:
            return sorted(t for t, _ in sorted(prices, key=lambda x: x[1])[:n])

        # off[k] / on[k]: cheapest (cost, chosen indices as a linked list) with k
        # slots chosen so far, the previous slot being off or on.
        unset = (float("inf"), None)
        off: list = [unset] * (n + 1)
        on: list = [unset] * (n + 1)
        off[0] = (0.0, None)
        if running:
            on[0] = (0.0, None)
        for i, (t, price) in enumerate(prices):
            if i and t - prices[i - 1][0] != step:
                # Gap in the feed: the pump cannot run on across it.
                off = [min(a, b, key=lambda x: x[0]) for a, b in zip(off, on)]
                on = [unset] * (n + 1)
            new_off = [min(a, b, key=lambda x: x[0]) for a, b in zip(off, on)]
            new_on: list = [unset] * (n + 1)
            for k in range(1, n + 1):
                start = off[k - 1][0] + START_PENALTY_EUR
                keep = on[k - 1][0]
                cost, chain = (keep, on[k - 1][1]) if keep <= start else (start, off[k - 1][1])
                if cost < float("inf"):
                    new_on[k] = (cost + price, (i, chain))
            off, on = new_off, new_on
        chain = min(off[n], on[n], key=lambda x: x[0])[1]
        chosen: list[datetime] = []
        while chain is not None:
            chosen.append(prices[chain[0]][0])
            chain = chain[1]
        return chosen[::-1]

    def _plan_for_deadline(
        self,
        now: datetime,
        shower_dt: datetime,
        target_temp: float,
        boiler_temp: float | None,
    ) -> tuple[list[datetime], int] | None:
        """Return (planned local slots, slot minutes), or None without a usable forecast."""
        if self._needed_slots(boiler_temp, target_temp, 60) == 0:
            return [], 60
        # Only a safety buffer — the number of slots already covers the heating time.
        # Subtracting a full heat-up here as well would count the same time twice
        # and drag the block another heat-up-length earlier than necessary.
        window_end = shower_dt - timedelta(minutes=DEADLINE_BUFFER_MINUTES)
        if window_end <= now:
            return [], 60
        hours_to_end = math.ceil((window_end - now).total_seconds() / 3600) + 1
        prices = self._get_forecast_prices(now, hours=hours_to_end)
        if not prices:
            return None
        slot_minutes = self._detect_slot_minutes(prices)
        current_slot = self._to_local_slot(now, now.tzinfo, slot_minutes)
        # A slot counts from its start, so its own length goes before the buffer:
        # measured from the start alone, the last quarter ended on the deadline.
        feasible = [
            (t, p) for t, p in prices
            if self._to_local_slot(t, now.tzinfo, slot_minutes) >= current_slot
            and t + timedelta(minutes=slot_minutes + DEADLINE_BUFFER_MINUTES) <= shower_dt
        ]
        if not feasible:
            return None
        # `now` may be a later planning start, and then the pump is not running yet.
        running = (
            self._heating
            and self._active_mode in (MODE_PRICE, MODE_SCHEDULE)
            and self._to_local_slot(dt_util.now(), now.tzinfo, slot_minutes) == current_slot
            and self._to_local_slot(feasible[0][0], now.tzinfo, slot_minutes) == current_slot
        )
        lag = self._startup_lag_minutes(now, running)
        slots = self._select_slots(
            feasible,
            self._needed_slots(boiler_temp, target_temp, slot_minutes, lag),
            slot_minutes,
            self._opt(OPT_PRICE_MODE_CONSECUTIVE, DEFAULT_PRICE_MODE_CONSECUTIVE),
            running,
        )
        return [self._to_local_slot(t, now.tzinfo, slot_minutes) for t in slots], slot_minutes

    def _in_cheap_slot_for_deadline(
        self,
        now: datetime,
        shower_dt: datetime,
        target_temp: float,
        boiler_temp: float | None,
    ) -> bool | None:
        """Return True if now is a cheap heating slot for shower_dt, None if no forecast."""
        plan = self._plan_for_deadline(now, shower_dt, target_temp, boiler_temp)
        if plan is None:
            return None
        slots, slot_minutes = plan
        return self._to_local_slot(now, now.tzinfo, slot_minutes) in slots

    def _planned_slots_for_deadline(
        self,
        now: datetime,
        shower_dt: datetime,
        target_temp: float,
        boiler_temp: float | None,
    ) -> list[datetime]:
        """Return sorted list of planned heating slot datetimes for a shower deadline."""
        plan = self._plan_for_deadline(now, shower_dt, target_temp, boiler_temp)
        return plan[0] if plan else []

    @staticmethod
    def _lift_target(start_temp: float | None, target_temp: float, normal_temp: float) -> float:
        """Target for a schedule session from start_temp: at least MIN_LIFT_C, at most normal_temp."""
        if start_temp is None:
            return target_temp
        return max(target_temp, min(normal_temp, start_temp + MIN_LIFT_C + TEMP_HYSTERESIS))

    def _price_topup_due(
        self, now: datetime, boiler_temp: float | None, normal_temp: float
    ) -> bool:
        """Whether pure price mode may start a session to normal_temp.

        Starting at the temperature where a session stops made the pump run ten
        minutes every hour for 0,1 °C. A session therefore starts below the dead
        band. Between MIN_LIFT_C and a wider band from the setpoint offset it also
        starts when standing losses would leave the next shower too cold, so that
        heat is bought in the cheap night instead of just before the deadline.
        """
        if boiler_temp is None:
            return False
        if boiler_temp < normal_temp - max(MIN_LIFT_C, self._effective_hysteresis()):
            return True
        if boiler_temp >= normal_temp - MIN_LIFT_C:
            return False
        ambient = self._ambient_temp(self._state_float(self.cfg.get(CONF_OUTSIDE_TEMP_SENSOR)))
        loss_rate = self._loss_rate_at(boiler_temp, ambient)
        schedules = self.entry.options.get(CONF_SHOWER_SCHEDULES, [])
        upcoming = self._upcoming_showers(now, schedules, normal_temp, hours=24)
        return any(
            boiler_temp - loss_rate * (shower_dt - now).total_seconds() / 3600
            < required_temp - TEMP_HYSTERESIS
            for shower_dt, required_temp in upcoming
        )

    def _decide_price_schedule(
        self,
        now: datetime,
        boiler_temp: float | None,
        normal_temp: float,
        skip_predictive: bool = False,
        price_eur: float | None = None,
    ) -> tuple[str, float] | None:
        """Deadline-aware price + schedule mode (merged).

        For each upcoming shower finds cheapest hours in [now .. deadline - buffer],
        with the number of hours derived from the learned heat-rate curve.
        Emergency heating fires within 2x the estimated heat-up time regardless of
        price or predictive flag, and then runs on until the water is hot: judged
        anew every minute, the tank warming up would itself end the emergency.
        Returns (MODE_SCHEDULE, target_temp) or None.
        """
        # Without a tank temperature there is nothing to plan on. An unknown reading
        # counted as "not hot yet", so restarting the ESP that serves the sensor
        # started a shower session on a tank at 59.8 °C.
        if boiler_temp is None:
            if self._heating and self._active_mode in (MODE_PRICE, MODE_SCHEDULE):
                return self._active_mode, self._session_target_temp or normal_temp
            return None

        # Price cap. Blocks *starting* on price grounds only: a shower that is
        # nearly due still heats through the emergency branch below, a session
        # already running is not cut off, and the safety modes are decided before
        # we ever get here. 0 means no cap.
        cap = self._opt(OPT_PRICE_THRESHOLD_EUR, DEFAULT_PRICE_THRESHOLD_EUR)
        price_too_high = cap > 0.0 and price_eur is not None and price_eur > cap

        schedules = self.entry.options.get(CONF_SHOWER_SCHEDULES, [])
        preheat_temp = self._opt(OPT_PREHEAT_TEMP, DEFAULT_PREHEAT_TEMP)
        upcoming = self._upcoming_showers(now, schedules, normal_temp)
        running = self._heating and self._active_mode == MODE_SCHEDULE
        if not running:
            self._emergency_shower = None

        # A running price session heats to normal_temp, which serves every shower
        # that needs no more. Taken over by the shower plan it was retargeted to
        # the shower temperature: it stopped at 49 °C and the restart for the rest
        # ran into the morning peak.
        if (
            self._heating
            and self._active_mode == MODE_PRICE
            and boiler_temp < normal_temp - TEMP_HYSTERESIS
            and all(required <= normal_temp for _, required in upcoming)
        ):
            return MODE_PRICE, normal_temp

        topup_due = self._price_topup_due(now, boiler_temp, normal_temp)

        for shower_dt, required_temp in upcoming:
            hours_until = (shower_dt - now).total_seconds() / 3600
            use_preheat = preheat_temp < required_temp and hours_until > 12.0
            target_temp = preheat_temp if use_preheat else required_temp

            # A session that starts just below the target would be done within
            # minutes. Let it lift the tank by at least MIN_LIFT_C instead.
            lift_from = self._session_start_temp if running else None
            if lift_from is None:
                lift_from = boiler_temp
            heat_to = self._lift_target(lift_from, target_temp, normal_temp)

            if boiler_temp >= target_temp - TEMP_HYSTERESIS:
                # Only for a session that started for this very target: after the
                # shower has passed, the next one must not keep it running.
                started_for_this = lift_from < target_temp - TEMP_HYSTERESIS
                if running and started_for_this and boiler_temp < heat_to - TEMP_HYSTERESIS:
                    return MODE_SCHEDULE, heat_to
                continue

            # Emergency: heat regardless of price/predictive within 2× the time
            # actually needed to reach shower temperature from the current tank temp.
            heat_up_required = self._heat_up_minutes(boiler_temp, required_temp)
            # The lag is a fixed delay, not part of the estimate the factor 2 is a
            # margin on, so it is added once.
            lag = self._startup_lag_minutes(now, self._heating)
            if (
                self._emergency_shower == shower_dt
                or hours_until * 60 <= lag + 2 * heat_up_required
            ):
                self._emergency_shower = shower_dt
                return MODE_SCHEDULE, max(required_temp, heat_to)

            if skip_predictive or price_too_high:
                continue

            if use_preheat and topup_due:
                # Topping up on price heats to normal_temp in the cheapest hours
                # of the coming day, so preheating next to it is redundant: it
                # only split the night into a 40 °C session and a price session.
                continue

            result = self._in_cheap_slot_for_deadline(
                now, shower_dt, heat_to, boiler_temp
            )
            if result is True:
                return MODE_SCHEDULE, heat_to
            if result is None:
                # No forecast — keep running if already heating to avoid false interruption,
                # otherwise fall back to fixed window near shower time.
                if self._heating and self._active_mode in (MODE_PRICE, MODE_SCHEDULE):
                    return MODE_SCHEDULE, heat_to
                if (shower_dt - now).total_seconds() / 60 <= lag + heat_up_required + 10:
                    return MODE_SCHEDULE, max(required_temp, heat_to)
            # result is False: current slot is not a planned cheap slot → stop/don't start

        # ── Fallback: pure price mode — heat to normal_temp during cheap hours ──
        # Applies when no shower schedule is defined, or all scheduled showers are already hot.
        if boiler_temp is not None and boiler_temp >= normal_temp - TEMP_HYSTERESIS:
            return None

        # Only a running *price* session may finish here. A schedule session whose
        # shower has passed used to land here too and was turned into a price
        # session to normal_temp, heating straight through the evening peak while
        # reporting "Lage prijs".
        if self._heating and self._active_mode == MODE_PRICE:
            return MODE_PRICE, normal_temp

        if skip_predictive or price_too_high:
            return None

        if not self._price_topup_due(now, boiler_temp, normal_temp):
            return None

        price_deadline = now + timedelta(hours=24)
        result = self._in_cheap_slot_for_deadline(now, price_deadline, normal_temp, boiler_temp)
        if result is True:
            return MODE_PRICE, normal_temp
        if result is None:
            # No forecast available — don't heat without price signal
            return None

        return None

    def _surplus_available(
        self, mode: str, threshold: float, surplus_w: float | None, power_w: float | None, now: datetime
    ) -> bool:
        """Whether there is enough solar surplus to start, or go on with, this mode.

        The pump eats its own surplus, so what it draws is added back; otherwise a
        session starting at the threshold ends itself the next minute. Without a
        power sensor any surplus left over will do. Exactly 0 says nothing while
        the pump runs: many sensors stop there when power is drawn from the grid.
        A running session only ends after SURPLUS_STOP_DELAY_MINUTES without
        enough surplus, so a passing cloud does not cost a start.
        """
        if surplus_w is None:
            enough = False
        elif not self._heating:
            enough = surplus_w >= threshold
        elif power_w is None:
            enough = surplus_w >= threshold or (surplus_w > 0 and self._active_mode == mode)
        else:
            enough = surplus_w >= threshold or (surplus_w != 0 and surplus_w + power_w >= threshold)

        if not (self._heating and self._active_mode == mode):
            return enough
        if enough:
            self._surplus_low_since = None
            return True
        if self._surplus_low_since is None:
            self._surplus_low_since = now
        return (now - self._surplus_low_since).total_seconds() < SURPLUS_STOP_DELAY_MINUTES * 60

    # ------------------------------------------------------------------
    # Mode decision — priority order
    # ------------------------------------------------------------------

    def _decide_mode(
        self,
        now: datetime,
        boiler_temp: float | None,
        surplus_w: float | None,
        price_eur: float | None,
        present: bool | None,
        power_w: float | None = None,
    ) -> tuple[str, float]:
        normal_temp = self._opt(OPT_NORMAL_TEMP, DEFAULT_NORMAL_TEMP)

        # 0. Handmatig aan
        if self._manual_heat:
            reached_target = (
                boiler_temp is not None
                and boiler_temp >= normal_temp - TEMP_HYSTERESIS
            )
            # Safety timeout: als de boiler na 4 uur nog steeds onder de doeltemperatuur
            # staat, is er waarschijnlijk iets mis (storing, stroomuitval). Reset dan
            # automatisch zodat Legionella en andere veiligheidsmodi niet geblokkeerd blijven.
            timed_out = (
                self._manual_heat_since is not None
                and (now - self._manual_heat_since).total_seconds() > 4 * 3600
                and not reached_target
            )
            if timed_out:
                _LOGGER.warning(
                    "DHW: handmatige modus timeout na 4u, boiler %.1f°C < %.1f°C — auto-reset",
                    boiler_temp if boiler_temp is not None else -99,
                    normal_temp - TEMP_HYSTERESIS,
                )
            if reached_target or timed_out:
                self._manual_heat = False
                self._manual_heat_since = None
            else:
                return MODE_MANUAL, normal_temp

        # 1. Anti-block: force short run if pump idle too long
        anti_block_days = self._opt(OPT_ANTI_BLOCK_DAYS, DEFAULT_ANTI_BLOCK_DAYS)
        idle_days = (
            (now - self._last_pump_run).total_seconds() / 86400
            if self._last_pump_run else 999
        )
        # A started run is finished on its own clock: idle_days drops to 0 as soon
        # as the pump is on, which used to leave the run open and skip the next one.
        if self._anti_block_start is None and idle_days >= anti_block_days:
            self._anti_block_start = now
        if self._anti_block_start is not None:
            elapsed_min = (now - self._anti_block_start).total_seconds() / 60
            if elapsed_min < ANTI_BLOCK_RUN_MINUTES:
                return MODE_ANTI_BLOCK, normal_temp
            # Run completed — reset
            self._anti_block_start = None
            self._last_pump_run = now

        # 2. Legionella — weekly safety run. Once triggered at the scheduled
        # day/hour, keeps heating until leg_temp is actually reached (or a
        # safety timeout expires) — independent of the wall-clock hour that
        # started it. This matters because reaching leg_temp can take longer
        # than one hour (measured heat rate is often only a few °C/h, and a
        # shower drawing hot water mid-run makes it slower still); cutting
        # the run off at the hour boundary regardless of temperature was the
        # original bug — it looked like it ran, but never finished.
        if self.legionella_mode_enabled:
            leg_temp = self._opt(OPT_LEGIONELLA_TEMP, DEFAULT_LEGIONELLA_TEMP)

            if not self._legionella_active and self._legionella_trigger_due(now):
                self._legionella_active = True
                self._legionella_start = now
                self._legionella_timed_out = False

            if self._legionella_active:
                # TEMP_HYSTERESIS, not the setpoint offset: that offset says when a
                # boiler is willing to start. Used here it ended a 65 °C run at 60 °C
                # and reported it as completed.
                target_reached = (
                    boiler_temp is not None
                    and boiler_temp >= leg_temp - TEMP_HYSTERESIS
                )
                elapsed_min = (now - self._legionella_start).total_seconds() / 60
                timed_out = elapsed_min >= LEGIONELLA_MAX_RUN_MINUTES

                if target_reached:
                    self._legionella_active = False
                    self._legionella_start = None
                    self._last_legionella_run = now
                elif timed_out:
                    self._legionella_active = False
                    self._legionella_start = None
                    self._legionella_timed_out = True
                    _LOGGER.warning(
                        "DHW: legionella-cyclus gestopt na %.0f min zonder %.1f°C "
                        "te bereiken (boiler op %s°C) — probeert volgende cyclus opnieuw",
                        elapsed_min, leg_temp,
                        f"{boiler_temp:.1f}" if boiler_temp is not None else "?",
                    )
                else:
                    return MODE_LEGIONELLA, leg_temp
        elif self._legionella_active:
            # Switched off during a run: cancelled, neither completed nor timed
            # out. Left active, it timed out days later once switched back on.
            self._legionella_active = False
            self._legionella_start = None
            self._legionella_timed_out = False

        # 3. Vacation status — detect before boost/solar/price so those modes respect it
        if self.vacation_mode_enabled and not self._vacation_manual:
            absence_hours = self._opt(OPT_VACATION_ABSENCE_HOURS, DEFAULT_VACATION_ABSENCE_HOURS)
            if present is True:
                self._absence_start = None
                self._vacation_active = False
            elif present is False:
                if self._absence_start is None:
                    self._absence_start = now
            absent_long_enough = (
                self._absence_start is not None
                and (now - self._absence_start).total_seconds() / 3600 >= absence_hours
            )
            if absent_long_enough:
                self._vacation_active = True
        elif not self.vacation_mode_enabled and not self._vacation_manual:
            self._absence_start = None
            self._vacation_active = False

        min_temp = self._opt(OPT_VACATION_MIN_TEMP, DEFAULT_VACATION_MIN_TEMP)

        if not (self._heating and self._active_mode in (MODE_BOOST, MODE_SOLAR)):
            self._surplus_low_since = None

        # 4. Boost — very large solar surplus; skip during vacation
        boost_threshold = self._opt(OPT_BOOST_THRESHOLD_W, DEFAULT_BOOST_THRESHOLD_W)
        boost_temp = self._opt(OPT_BOOST_TEMP, DEFAULT_BOOST_TEMP)
        if (
            self.boost_mode_enabled
            and not self._vacation_active
            and self._wants_heat(boiler_temp, boost_temp, MODE_BOOST)
            and self._surplus_available(MODE_BOOST, boost_threshold, surplus_w, power_w, now)
        ):
            return MODE_BOOST, boost_temp

        # 5. Solar — moderate surplus; during vacation cap target to min_temp (free energy)
        solar_threshold = self._opt(OPT_SOLAR_THRESHOLD_W, DEFAULT_SOLAR_THRESHOLD_W)
        solar_target = min_temp if self._vacation_active else normal_temp
        if (
            self.solar_mode_enabled
            and self._wants_heat(boiler_temp, solar_target, MODE_SOLAR)
            and self._surplus_available(MODE_SOLAR, solar_threshold, surplus_w, power_w, now)
        ):
            return MODE_SOLAR, solar_target

        # 6. Deadline-aware price + schedule (merged) — skip during vacation
        if self.price_mode_enabled and not self._vacation_active:
            # Passing up tonight's cheap hours because the coming day is sunny only pays
            # off if that surplus will actually be used, so this requires solar
            # mode to be on. Predictive heating was dead for a long time — it read
            # a weather attribute Home Assistant had removed — and reviving it
            # while solar mode was off would leave the tank cold, waiting for sun
            # the integration never harvests.
            predictive = (
                self._opt(OPT_PREDICTIVE_HEATING, DEFAULT_PREDICTIVE_HEATING)
                and self.solar_mode_enabled
            )
            skip_predictive = predictive and self._sunny_ahead
            result = self._decide_price_schedule(
                now, boiler_temp, normal_temp, skip_predictive, price_eur
            )
            if result is not None:
                return result

        # 7. Vacation — hold minimum temperature. Starts as soon as the tank drops
        # below it and heats a dead band above it. Aiming at the minimum itself
        # put the start a setpoint offset lower: 20 °C for a minimum of 25.
        if self._vacation_active:
            hold_to = min_temp + max(MIN_LIFT_C + TEMP_HYSTERESIS, self._effective_hysteresis())
            if self._heating and self._active_mode == MODE_VACATION:
                if boiler_temp is None or boiler_temp < hold_to - TEMP_HYSTERESIS:
                    return MODE_VACATION, hold_to
            elif boiler_temp is not None and boiler_temp < min_temp:
                return MODE_VACATION, hold_to

        return MODE_IDLE, normal_temp

    def _legionella_trigger_due(self, now: datetime) -> bool:
        """True once per configured day/hour, gated by the cooldown since the last SUCCESSFUL run.

        Only starts a new cycle — once started, `_decide_mode` keeps it running
        past this hour via `self._legionella_active` until leg_temp is reached
        or the safety timeout fires.
        """
        ll_day = int(self._opt(OPT_LEGIONELLA_DAY, DEFAULT_LEGIONELLA_DAY))
        ll_hour = int(self._opt(OPT_LEGIONELLA_HOUR, DEFAULT_LEGIONELLA_HOUR))
        if now.weekday() != ll_day or now.hour != ll_hour:
            return False
        if self._last_legionella_run is not None and (now - self._last_legionella_run).days < 6:
            return False
        return True

    def _calc_next_heating(self, now: datetime) -> datetime | None:
        if self._heating:
            return None  # already heating — card shows "Nu aan het verwarmen"
        if self._vacation_active or not self.price_mode_enabled:
            return None
        schedules = self.entry.options.get(CONF_SHOWER_SCHEDULES, [])

        boiler_temp = self._state_float(self.cfg.get(CONF_BOILER_TEMP_SENSOR))
        normal_temp = self._opt(OPT_NORMAL_TEMP, DEFAULT_NORMAL_TEMP)
        preheat_temp = self._opt(OPT_PREHEAT_TEMP, DEFAULT_PREHEAT_TEMP)
        # Same rule as _decide_price_schedule: no preheat while topping up is due.
        topup_due = self._price_topup_due(now, boiler_temp, normal_temp)
        candidates: list[datetime] = []

        for shower_dt, required_temp in self._upcoming_showers(now, schedules, normal_temp):
            hours_until = (shower_dt - now).total_seconds() / 3600

            # Skip entirely if boiler already at required_temp
            if boiler_temp is not None and boiler_temp >= required_temp - TEMP_HYSTERESIS:
                continue

            use_preheat = preheat_temp < required_temp and hours_until > 12.0 and not topup_due
            lag = self._startup_lag_minutes(now, False)
            heat_up_preheat = lag + self._heat_up_minutes(boiler_temp, preheat_temp)
            heat_up_required = lag + self._heat_up_minutes(boiler_temp, required_temp)

            # Phase 1: preheat if shower is far and preheat not yet reached
            if use_preheat and (boiler_temp is None or boiler_temp < preheat_temp - TEMP_HYSTERESIS):
                slots = self._planned_slots_for_deadline(
                    now, shower_dt, self._lift_target(boiler_temp, preheat_temp, normal_temp), boiler_temp
                )
                if slots:
                    future = [s for s in slots if s > now]
                    candidates.append(min(future) if future else now)
                else:
                    fallback = shower_dt - timedelta(minutes=heat_up_preheat + 10)
                    if fallback > now:
                        candidates.append(fallback.astimezone(now.tzinfo))

            # Phase 2: final push to required_temp within 12h window
            phase2_start = max(now, (shower_dt - timedelta(hours=12)).astimezone(now.tzinfo))
            if phase2_start < shower_dt - timedelta(minutes=heat_up_required):
                slots2 = self._planned_slots_for_deadline(
                    phase2_start, shower_dt,
                    self._lift_target(boiler_temp, required_temp, normal_temp), boiler_temp
                )
                if slots2:
                    future2 = [s for s in slots2 if s > now]
                    if future2:
                        candidates.append(min(future2))
                else:
                    fallback = shower_dt - timedelta(minutes=heat_up_required + 10)
                    if fallback > now:
                        candidates.append(fallback.astimezone(now.tzinfo))

        # Topping up on price runs next to the shower plan and often comes first
        future = [s for s in self._price_fallback_slots(now, boiler_temp, normal_temp) if s > now]
        if future:
            candidates.append(min(future))

        return min(candidates) if candidates else None

    def _price_fallback_slots(
        self, now: datetime, boiler_temp: float | None, normal_temp: float
    ) -> list[datetime]:
        """Planned slots for pure price mode — topping up to normal_temp within 24h.

        Pure price mode has no shower deadline to hang a plan on, so both
        _calc_next_heating and _calc_planned_slots used to bail out whenever the
        shower schedule was empty (or every scheduled shower was already hot) and
        reported that nothing was planned while a cheap block was in fact waiting.
        Mirrors the fallback at the end of _decide_price_schedule.
        """
        if not self._price_topup_due(now, boiler_temp, normal_temp):
            return []
        return self._planned_slots_for_deadline(
            now, now + timedelta(hours=24), normal_temp, boiler_temp
        )

    def _calc_planned_slots(self, now: datetime) -> list[str]:
        """Return ISO timestamps of all planned heating slots across upcoming shower deadlines."""
        if self._vacation_active or not self.price_mode_enabled:
            return []
        schedules = self.entry.options.get(CONF_SHOWER_SCHEDULES, [])

        boiler_temp = self._state_float(self.cfg.get(CONF_BOILER_TEMP_SENSOR))
        normal_temp = self._opt(OPT_NORMAL_TEMP, DEFAULT_NORMAL_TEMP)
        preheat_temp = self._opt(OPT_PREHEAT_TEMP, DEFAULT_PREHEAT_TEMP)
        topup_due = self._price_topup_due(now, boiler_temp, normal_temp)
        all_slots: set[datetime] = set()

        for shower_dt, required_temp in self._upcoming_showers(now, schedules, normal_temp):
            hours_until = (shower_dt - now).total_seconds() / 3600

            if boiler_temp is not None and boiler_temp >= required_temp - TEMP_HYSTERESIS:
                continue

            use_preheat = preheat_temp < required_temp and hours_until > 12.0 and not topup_due
            heat_up_required = (
                self._startup_lag_minutes(now, self._heating)
                + self._heat_up_minutes(boiler_temp, required_temp)
            )

            # Phase 1: preheat slots
            if use_preheat and (boiler_temp is None or boiler_temp < preheat_temp - TEMP_HYSTERESIS):
                for slot in self._planned_slots_for_deadline(
                    now, shower_dt, self._lift_target(boiler_temp, preheat_temp, normal_temp), boiler_temp
                ):
                    all_slots.add(slot)

            # Phase 2: final-push slots within 12h window
            phase2_start = max(now, (shower_dt - timedelta(hours=12)).astimezone(now.tzinfo))
            if phase2_start < shower_dt - timedelta(minutes=heat_up_required):
                for slot in self._planned_slots_for_deadline(phase2_start, shower_dt,
                    self._lift_target(boiler_temp, required_temp, normal_temp), boiler_temp):
                    all_slots.add(slot)

        # Topping up on price runs next to the shower plan. Once it starts it heats
        # to normal_temp, so shower slots after that moment will not be needed.
        topup = self._price_fallback_slots(now, boiler_temp, normal_temp)
        if topup:
            all_slots = {slot for slot in all_slots if slot < min(topup)} | set(topup)

        return [slot.isoformat() for slot in sorted(all_slots)]

    # ------------------------------------------------------------------
    # Hardware control
    # ------------------------------------------------------------------

    async def _apply_control(
        self,
        mode: str,
        desired_temp: float,
        boiler_temp: float | None,
        power_w: float | None,
        meter_kwh: float | None,
        now: datetime,
    ) -> None:
        should_heat = mode != MODE_IDLE

        # Always update the displayed mode so sensors reflect reality immediately
        # (e.g. after a HA restart where the boiler was already heating).
        self._active_mode = mode
        prev_mode = self._applied_mode

        if should_heat != self._heating:
            # Anti-short-cycle: don't switch the pump within MIN_CYCLE_MINUTES. A new
            # target or mode while it keeps running is not a switch and goes through.
            # Legionella and anti-block are safety/maintenance modes — never delay them.
            if (
                self._last_switch_time is not None
                and mode not in (MODE_ANTI_BLOCK, MODE_LEGIONELLA)
                and (now - self._last_switch_time).total_seconds() / 60 < MIN_CYCLE_MINUTES
            ):
                return
            self._heating = should_heat
            self._last_switch_time = now

            if should_heat:
                await self._set_target_temp(desired_temp)
                await self._turn_on_heatpump()
                await self._set_eheater(mode == MODE_BOOST, desired_temp)
                self._begin_session(now, boiler_temp, meter_kwh, desired_temp)
                log = _LOGGER.debug if mode == MODE_ANTI_BLOCK else _LOGGER.info
                log("DHW: start heating mode=%s target=%.1f°C", mode, desired_temp)
                await self._notify(f"Boiler verwarming gestart ({mode}), doel: {desired_temp:.0f}°C")
            else:
                await self._turn_off_heatpump()
                self._remember_stirred_tank(now, boiler_temp)
                self._thermal_ref_temp = None
                log = _LOGGER.debug if prev_mode == MODE_ANTI_BLOCK else _LOGGER.info
                log("DHW: stop heating previous_mode=%s", prev_mode)
                self._last_session["running_kwh"] = 0.0
                self._last_session["running_cost"] = 0.0
                if prev_mode == MODE_LEGIONELLA:
                    # Only a run that reached its temperature in this session is
                    # done; one that was switched off is not reported as such.
                    completed = (
                        self._last_legionella_run is not None
                        and self._session_start is not None
                        and self._last_legionella_run >= self._session_start
                    )
                    if self._legionella_timed_out:
                        await self._notify(
                            "⚠️ Legionella preventie niet voltooid: doeltemperatuur "
                            "niet bereikt binnen de veiligheidslimiet."
                        )
                    elif completed:
                        await self._notify("Legionella preventie run voltooid.")
                if prev_mode == MODE_ANTI_BLOCK:
                    self._last_pump_run = now

        elif should_heat:
            # Still heating: pass on a new target, also within the same mode (preheat
            # → shower temperature). Compared with what was asked for, not with the
            # value clamped to the boiler's range, which would resend it every minute.
            if desired_temp != self._session_target_temp:
                await self._set_target_temp(desired_temp)
                self._session_target_temp = desired_temp
            if mode == MODE_BOOST and prev_mode != MODE_BOOST:
                await self._set_eheater(True, desired_temp)
            elif prev_mode == MODE_BOOST and mode != MODE_BOOST:
                await self._set_eheater(False)

        # After boost: restore normal temp
        if prev_mode == MODE_BOOST and mode == MODE_IDLE:
            await self._set_target_temp(self._opt(OPT_NORMAL_TEMP, DEFAULT_NORMAL_TEMP))

        self._applied_mode = mode

        if self._heating:
            self._last_pump_run = now

    async def _set_target_temp(self, temp: float) -> None:
        entity_id = self.cfg.get(CONF_TARGET_TEMP_ENTITY)
        if not entity_id:
            return

        # Clamp to entity min/max so we never send an out-of-range value
        state = self.hass.states.get(entity_id)
        if state:
            try:
                min_val = float(state.attributes.get("min", 0))
                max_val = float(state.attributes.get("max", 100))
                clamped = max(min_val, min(max_val, temp))
                if clamped != temp:
                    # Raising a target to the boiler's minimum is routine: the
                    # session still ends at its own target, because the pump is
                    # switched off there. Some boilers start at 55 °C, so every
                    # shower or preheat session logged a warning. Lowering one
                    # means the target can never be reached, which does matter.
                    log = _LOGGER.debug if clamped > temp else _LOGGER.warning
                    log(
                        "DHW: target temp %.1f°C clamped to %.1f°C (entity range %.1f–%.1f)",
                        temp, clamped, min_val, max_val,
                    )
                temp = clamped
            except (TypeError, ValueError):
                pass

        domain = entity_id.split(".")[0]
        try:
            if domain == "climate":
                await self.hass.services.async_call(
                    "climate", "set_temperature", {"entity_id": entity_id, "temperature": temp}, blocking=True
                )
            else:
                await self.hass.services.async_call(
                    domain, "set_value", {"entity_id": entity_id, "value": temp}, blocking=True
                )
        except Exception as err:
            _LOGGER.warning("DHW: kon doeltemperatuur niet instellen op %s: %s", entity_id, err)

    async def _set_eheater(self, active: bool, temp: float = 0.0) -> None:
        """Turn the electric heater on or off, and set its setpoint when activating."""
        sw = self.cfg.get(CONF_EHEATER_SWITCH)
        if not sw:
            return
        service = "turn_on" if active else "turn_off"
        await self.hass.services.async_call(
            "homeassistant", service, {"entity_id": sw}, blocking=True
        )
        if active:
            setpoint = self.cfg.get(CONF_EHEATER_SETPOINT_ENTITY)
            if setpoint:
                try:
                    await self.hass.services.async_call(
                        setpoint.split(".")[0],
                        "set_value",
                        {"entity_id": setpoint, "value": temp},
                        blocking=True,
                    )
                except Exception as err:
                    _LOGGER.warning("DHW: kon eheater setpoint niet instellen op %s: %s", setpoint, err)

    async def _turn_on_heatpump(self) -> None:
        sw = self.cfg.get(CONF_HEATPUMP_SWITCH)
        if sw:
            await self.hass.services.async_call(
                "homeassistant", "turn_on", {"entity_id": sw}, blocking=True
            )

    async def _turn_off_heatpump(self) -> None:
        for key in (CONF_HEATPUMP_SWITCH, CONF_EHEATER_SWITCH):
            sw = self.cfg.get(key)
            if sw:
                await self.hass.services.async_call(
                    "homeassistant", "turn_off", {"entity_id": sw}, blocking=True
                )

    # ------------------------------------------------------------------
    # Session tracking + COP calculation
    # ------------------------------------------------------------------

    def _counted_rise(self, boiler_temp: float) -> float:
        """Return the temperature rise (°C) to book as heat stored this tick.

        Only rises above the last counted temperature are heat from the pump. A
        fall is never negative heat: either a start-up dip of a few tenths, which
        the session recovers and which is therefore not counted on the way back
        up either, or hot water being drawn off (_draw_off stays set until the
        temperature rises again, and _track_session leaves those ticks out of the
        COP). Booking a draw-off as negative
        heat once took 2.9 kWh off the period totals in a single session (49 →
        36.5 °C while heating), so on a draw-off the reference follows the
        temperature down and reheating from there counts in full.
        """
        ref = self._thermal_ref_temp
        if ref is None:
            self._thermal_ref_temp = boiler_temp
            return 0.0
        if boiler_temp > ref:
            self._draw_off = False
            self._thermal_ref_temp = boiler_temp
            return boiler_temp - ref
        if self._draw_off or ref - boiler_temp > DRAW_OFF_DROP_C:
            self._draw_off = True
            self._thermal_ref_temp = boiler_temp
        return 0.0

    async def _track_session(
        self,
        boiler_temp: float | None,
        power_w: float | None,
        price_eur: float | None,
        outside_temp: float | None,
        ambient_temp: float | None,
        meter_kwh: float | None,
        now: datetime,
        desired_temp: float = 0.0,
        desired_mode: str = MODE_IDLE,
    ) -> None:
        if not self._heating or self._session_start is None:
            return

        if meter_kwh is not None and self._energy_meter_prev is not None:
            kwh_delta = meter_kwh - self._energy_meter_prev
            if not 0.0 <= kwh_delta <= MAX_METER_DELTA_KWH:
                # The meter reset. A Zigbee plug reports 0 kWh while it boots,
                # so every power cut yields one tick of -194 kWh followed by one
                # of +194 kWh. The kWh counters survive that because they are
                # derived from the period baselines, but the cost accumulators
                # are not: eighteen trips of the earth-leakage breaker in
                # October 2026 booked EUR 85.84 of electricity never used.
                # Nothing was consumed while the meter was down, so book nothing
                # and let the next tick re-anchor on the new reading.
                _LOGGER.warning(
                    "DHW: energiemeter sprong van %.2f naar %.2f kWh — tick niet "
                    "geboekt (meterreset of stroomonderbreking)",
                    self._energy_meter_prev, meter_kwh,
                )
                kwh_delta = 0.0
        else:
            kwh_delta = (power_w or 0) * UPDATE_INTERVAL / 3_600_000
        # The pump runs on while the price sensor drops out, also across a
        # restart: those minutes cost what the last known price said, not EUR 0.
        price = price_eur if price_eur is not None else self._last_price_eur
        cost_delta = kwh_delta * (price or 0.0)
        _LOGGER.debug(
            "DHW session tick: kwh_delta=%.4f cost_delta=%.5f price=%.4f monthly_cost_before=%.4f",
            kwh_delta, cost_delta, price or 0.0, self._monthly_cost,
        )

        self._monthly_kwh += kwh_delta
        self._monthly_cost += cost_delta
        self._yearly_kwh += kwh_delta
        self._yearly_cost += cost_delta
        self._monthly_heating_kwh += kwh_delta
        self._yearly_heating_kwh += kwh_delta

        sess = self._last_session
        sess["running_kwh"] = sess.get("running_kwh", 0.0) + kwh_delta
        sess["running_cost"] = sess.get("running_cost", 0.0) + cost_delta
        sess["kwh"] = sess["running_kwh"]
        sess["cost"] = round(sess["running_cost"], 3)

        # COP: accumulate thermal energy per tick (stored + lost to ambient).
        # Per-tick ΔT avoids needing a stable start_temp and naturally handles
        # multi-phase sessions (preheat → final push). Heat loss correction ensures
        # energy delivered but lost to ambient is counted, giving a realistic COP.
        # Both terms are temperature changes (°C) and must go through the tank's
        # heat capacity to become kWh — adding the loss in °C once inflated the
        # COP by ~20%.
        tank_vol = self._opt(OPT_TANK_VOLUME_L, DEFAULT_TANK_VOLUME_L)
        # A missing reading is skipped; the reference survives, so the rise during
        # a sensor dropout is still counted once the sensor is back.
        if boiler_temp is not None:
            rise = self._counted_rise(boiler_temp)
            self._watch_for_heat(boiler_temp, now)
            if self._cold_from is not None:
                # Heat the sensor cannot see is kept out of the COP on both sides:
                # heat delivered while water is drawn off leaves with that water,
                # and in the start-up time it goes into the cold water below the
                # sensor. Counting that hour's electricity without its heat put a
                # night session at a COP of 2.58 that ran at about 3. The meter
                # only moves in 0.1 kWh steps, so the share is taken from the
                # power reading as long as there is one.
                excluded = kwh_delta if power_w is None else power_w * UPDATE_INTERVAL / 3_600_000
                sess["cop_excluded_kwh"] = sess.get("cop_excluded_kwh", 0.0) + excluded
                self._monthly_heating_kwh -= excluded
                self._yearly_heating_kwh -= excluded
            else:
                kwh_per_degree = tank_vol * WATER_SPECIFIC_HEAT_KJ / 3600
                loss_degrees = self._loss_rate_at(boiler_temp, ambient_temp) * (UPDATE_INTERVAL / 3600)
                delta_thermal = kwh_per_degree * (rise + loss_degrees)
                sess["thermal_kwh"] = sess.get("thermal_kwh", 0.0) + delta_thermal
                self._monthly_thermal_kwh += delta_thermal
                self._yearly_thermal_kwh += delta_thermal

        cop_kwh = sess.get("running_kwh", 0.0) - sess.get("cop_excluded_kwh", 0.0)
        if cop_kwh >= MIN_SESSION_COP_KWH and sess.get("thermal_kwh", 0.0) > 0:
            sess["cop"] = round(sess["thermal_kwh"] / cop_kwh, 2)

        # Session complete when boiler reaches its target. While the pump goes on
        # heating that is the target it goes on with: a shower session that price
        # mode continues to 55 °C used to count as done at 49 °C, with half the
        # heat-up time and an early "klaar". When it stops, _decide_mode reports
        # IDLE with normal_temp, so the target set for the session counts then.
        if desired_mode != MODE_IDLE and desired_temp > 0:
            target_temp = desired_temp
        elif self._session_target_temp is not None and self._session_target_temp > 0:
            target_temp = self._session_target_temp
        else:
            target_temp = self._opt(OPT_NORMAL_TEMP, DEFAULT_NORMAL_TEMP)
        if (
            not self._session_notified
            and boiler_temp is not None
            and boiler_temp >= target_temp - TEMP_HYSTERESIS
        ):
            self._session_notified = True
            duration_min = (now - self._session_start).total_seconds() / 60
            # A session that completes within a few minutes only means the tank was
            # already at temperature. Averaging those in halves the apparent heat-up
            # time and makes every deadline calculation start far too late.
            if duration_min >= MIN_HEAT_UP_SAMPLE_MINUTES:
                self._heat_up_samples.append(duration_min)
                if len(self._heat_up_samples) > HEAT_UP_SAMPLE_SIZE:
                    self._heat_up_samples.pop(0)

            # Track heating rate (°C/hour) for dynamic cheap-hours calculation
            start_temp = self._session_start_temp
            if start_temp is not None and boiler_temp > start_temp and duration_min > 0:
                delta_t = boiler_temp - start_temp
                rate = delta_t / (duration_min / 60)
                if 1.0 <= rate <= 50.0:
                    self._heat_rate_samples.append(rate)
                    if len(self._heat_rate_samples) > HEAT_UP_SAMPLE_SIZE:
                        self._heat_rate_samples.pop(0)

            final_cop = sess.get("cop")
            # Same reasoning as heat_up_samples: a few ticks of ΔT against a
            # 0.1 kWh meter step gives a meaningless ratio.
            if final_cop and duration_min >= MIN_HEAT_UP_SAMPLE_MINUTES:
                self._cop_sessions.append([sess["thermal_kwh"], cop_kwh])
                if len(self._cop_sessions) > HEAT_UP_SAMPLE_SIZE:
                    self._cop_sessions.pop(0)

            cop_str = f", COP {final_cop:.1f}" if final_cop else ""
            outside_str = f" (buiten {outside_temp:.0f}°C)" if outside_temp is not None else ""
            await self._notify(
                f"Boiler klaar: {sess['running_kwh']:.2f} kWh, "
                f"€{sess['running_cost']:.2f} kosten"
                f"{cop_str}{outside_str}"
            )
            _LOGGER.debug(
                "DHW session: %.2f kWh, €%.3f, COP=%s, %.1f min heat-up",
                sess["running_kwh"], sess["running_cost"], final_cop, duration_min,
            )

    # ------------------------------------------------------------------
    # Shower readiness warning
    # ------------------------------------------------------------------

    async def _check_shower_readiness(self, now: datetime, boiler_temp: float | None) -> None:
        """Warn via push if water won't reach temperature before a scheduled shower."""
        if boiler_temp is None:
            return

        normal_temp = self._opt(OPT_NORMAL_TEMP, DEFAULT_NORMAL_TEMP)
        schedules = self.entry.options.get(CONF_SHOWER_SCHEDULES, [])

        # Warning window: 10–90 min before the shower. _upcoming_showers counts
        # real time, and a shower just after midnight is on the next day's list.
        in_window = {
            shower_dt.isoformat(): (shower_dt, required_temp)
            for shower_dt, required_temp in self._upcoming_showers(now, schedules, normal_temp, hours=2)
            if 10 < (shower_dt - now).total_seconds() / 60 < 90
        }
        self._shower_warning_sent &= set(in_window)

        for key, (shower_dt, required_temp) in in_window.items():
            if key in self._shower_warning_sent:
                continue

            minutes_until = (shower_dt - now).total_seconds() / 60
            shower_time = shower_dt.astimezone(now.tzinfo)

            heat_up_min = (
                self._startup_lag_minutes(now, self._heating)
                + self._heat_up_minutes(boiler_temp, float(required_temp))
            )
            if boiler_temp < required_temp - TEMP_HYSTERESIS and minutes_until < heat_up_min:
                self._shower_warning_sent.add(key)
                await self._notify(
                    f"⚠️ Water waarschijnlijk niet op tijd warm voor "
                    f"{shower_time.strftime('%H:%M')}! "
                    f"Huidig: {boiler_temp:.0f}°C, nodig: {required_temp:.0f}°C, "
                    f"verwachte opwarmtijd: {heat_up_min:.0f} min."
                )

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------

    async def _notify(self, message: str) -> None:
        service = self.cfg.get(CONF_NOTIFY_SERVICE)
        if not service:
            return
        parts = service.split(".")
        if len(parts) != 2:
            return
        try:
            await self.hass.services.async_call(
                parts[0], parts[1],
                {"message": message, "title": "Warmtepomp Boiler"},
                blocking=False,
            )
        except Exception as err:
            _LOGGER.warning("DHW notify failed: %s", err)

    # ------------------------------------------------------------------
    # Status text
    # ------------------------------------------------------------------

    def _build_status_text(
        self,
        boiler_temp: float | None,
        surplus_w: float | None,
        price_eur: float | None,
        outside_temp: float | None,
        desired_temp: float | None = None,
    ) -> str:
        mode = self._active_mode
        outside = f" · buiten {outside_temp:.0f}°C" if outside_temp is not None else ""
        target = f" → {desired_temp:.0f}°C" if desired_temp is not None else ""
        if mode == MODE_IDLE:
            if self._vacation_active:
                min_temp = self._opt(OPT_VACATION_MIN_TEMP, DEFAULT_VACATION_MIN_TEMP)
                return f"Vakantie — minimum {min_temp:.0f}°C{outside}"
            return f"Standby{outside}"
        if mode == MODE_SOLAR:
            return f"Zonne-energie ({surplus_w:.0f} W overschot){target}{outside}" if surplus_w else f"Zonne-energie{target}{outside}"
        if mode == MODE_BOOST:
            return f"Boost ({surplus_w:.0f} W overschot){target}{outside}" if surplus_w else f"Boost{target}{outside}"
        if mode == MODE_PRICE:
            return f"Lage prijs (€{price_eur:.3f}/kWh){target}{outside}" if price_eur else f"Lage prijs{target}{outside}"
        if mode == MODE_SCHEDULE:
            return f"Douche schema{target}{outside}"
        if mode == MODE_LEGIONELLA:
            leg_temp = self._opt(OPT_LEGIONELLA_TEMP, DEFAULT_LEGIONELLA_TEMP)
            return f"Legionella preventie → {leg_temp:.0f}°C"
        if mode == MODE_VACATION:
            min_temp = self._opt(OPT_VACATION_MIN_TEMP, DEFAULT_VACATION_MIN_TEMP)
            return f"Vakantie — minimum {min_temp:.0f}°C{target}{outside}"
        if mode == MODE_MANUAL:
            return f"Handmatig aan{target}{outside}"
        if mode == MODE_ANTI_BLOCK:
            return "Anti-blokkeer run"
        return mode.capitalize()

    # ------------------------------------------------------------------
    # Public properties
    # ------------------------------------------------------------------

    @property
    def active_mode(self) -> str:
        return self._active_mode

    @property
    def next_heating(self) -> datetime | None:
        return self._next_heating

    @property
    def vacation_active(self) -> bool:
        """True als vakantie modus actief is (manueel of auto-detectie)."""
        return self._vacation_active

    @vacation_active.setter
    def vacation_active(self, value: bool) -> None:
        """Handmatige "Op vakantie" schakelaar. Presence negeert handmatige instelling."""
        self._vacation_manual = value
        self._vacation_active = value
        if not value:
            self._absence_start = None
