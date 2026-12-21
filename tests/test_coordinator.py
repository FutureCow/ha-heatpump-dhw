"""One test per way the controller has misbehaved, or could."""
import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from conftest import CLOCK, CURVE


def simulate(r, minutes, temp, each=lambda: None, lag=0):
    """Run the tank forward: it heats along CURVE while the pump is on. Returns (starts, temp).

    With a lag the sensor stays put for that many minutes after each start, as
    the real tank does while the pump heats the cold water at the bottom first.
    """
    starts, was_on, on_for = 0, r.on, 0
    for _ in range(minutes):
        each()
        r.set(temp=round(temp, 1))
        r.tick()
        starts += r.on and not was_on
        was_on = r.on
        on_for = on_for + 1 if r.on else 0
        if not r.on:
            temp -= 0.005
        elif on_for > lag:
            temp += CURVE[int(temp // 5) * 5] / 60
    return starts, temp


# 1. Emergency heating

def test_emergency_session_runs_on_until_the_shower_temperature(rig):
    r = rig(38, hour=12, showers=[("17:00", 50)])
    r.prices(lambda h: 0.3 + 0.01 * (16 - h) if h < 17 else 0.5)
    temp = 38.0
    while not r.on:
        _, temp = simulate(r, 1, temp)
    while r.on:
        _, temp = simulate(r, 1, temp)
    assert temp >= 48.9


# 2. Restart during a session

def running_price_session(rig):
    r = rig(48)
    r.prices(lambda h: 0.3)
    r.tick(20)
    r.set(temp=52.5)
    r.tick(2)
    assert r.on and r.c.active_mode == "price"
    return r


def test_price_session_survives_a_restart(rig):
    r = running_price_session(rig)
    started = r.c._session_start
    r.restart()
    r.tick(10)
    assert r.on and r.c.active_mode == "price"
    assert r.c._session_start == started


def test_price_session_survives_a_restart_while_the_boiler_is_still_offline(rig):
    r = running_price_session(rig)
    r.restart()
    r.set(switch="unavailable", temp="unavailable")
    r.tick(2)
    r.set(switch="on", temp=52.5)
    r.tick(10)
    assert r.on and r.c.active_mode == "price"


def test_session_is_dropped_when_the_pump_turns_out_to_be_off_after_a_restart(rig):
    r = running_price_session(rig)
    r.set(switch="off")
    r.restart()
    r.tick(10)
    assert not r.on and r.c.active_mode == "idle"


def test_manual_heating_survives_a_restart(rig):
    r = rig(45)
    r.c.manual_heat_enabled = True
    r.tick(2)
    r.restart()
    r.tick(10)
    assert r.on and r.c.active_mode == "manual"


def test_coordinator_that_was_shut_down_no_longer_writes_storage(rig):
    r = rig(54)
    r.tick()
    old = r.c
    asyncio.run(old.async_shutdown())
    assert old.base_shutdown
    r.hass.stored = {"written_by": "new coordinator"}
    asyncio.run(old._save_state())
    assert r.hass.stored == {"written_by": "new coordinator"}


# 3. Energy meter that restarts

def with_totals(rig):
    r = rig(54)
    r.hass.stored.update(month_start_meter=70.0, year_start_meter=10.0, monthly_kwh=30.0, yearly_kwh=90.0)
    r.restart()
    data = r.tick()
    assert (data["monthly_kwh"], data["yearly_kwh"]) == (30, 90)
    return r


def test_totals_hold_while_the_meter_briefly_reports_zero(rig):
    r = with_totals(rig)
    r.set(meter=0)
    data = r.tick()
    assert (data["monthly_kwh"], data["yearly_kwh"]) == (30, 90)
    r.set(meter=100.5)
    data = r.tick()
    assert (data["monthly_kwh"], data["yearly_kwh"]) == (30.5, 90.5)


def test_totals_hold_when_the_meter_reports_zero_right_after_a_restart(rig):
    r = with_totals(rig)
    r.set(meter=0)
    r.restart()
    data = r.tick()
    assert (data["monthly_kwh"], data["yearly_kwh"]) == (30, 90)


def test_new_year_while_the_meter_reports_zero(rig, clock):
    r = with_totals(rig)
    clock[0] = clock[0].replace(month=12, day=31, hour=23, minute=59)
    r.tick()
    r.set(meter=0)
    r.tick()
    r.set(meter=100.2)
    data = r.tick()
    assert (data["monthly_kwh"], data["yearly_kwh"]) == (0.2, 0.2)


def test_replaced_meter_counts_on_from_the_old_totals(rig):
    r = with_totals(rig)
    r.set(meter=0)
    r.tick(40)
    r.set(meter=1)
    data = r.tick(40)
    assert (data["monthly_kwh"], data["yearly_kwh"]) == (30, 90)
    r.set(meter=1.5)
    data = r.tick()
    assert (data["monthly_kwh"], data["yearly_kwh"]) == (30.5, 90.5)


# 4. Solar mode

def sun(r, available):
    """Surplus as the grid meter sees it: never below zero, less what the pump draws itself."""
    def each():
        draw = 500 if r.on else 0
        r.set(surplus=max(0, available() - draw), power=draw)
    return each


def test_solar_mode_does_not_switch_itself_off(rig):
    r = rig(40, solar=True, price=False)
    starts, _ = simulate(r, 120, 40.0, sun(r, lambda: 700))
    assert starts == 1 and r.on


def test_solar_mode_rides_out_a_short_cloud(rig):
    r = rig(40, solar=True, price=False)
    simulate(r, 20, 40.0, sun(r, lambda: 900))
    starts, _ = simulate(r, 5, 42.0, sun(r, lambda: 0))
    assert starts == 0 and r.on


def test_solar_mode_stops_when_the_sun_is_gone(rig):
    r = rig(40, solar=True, price=False)
    simulate(r, 20, 40.0, sun(r, lambda: 900))
    simulate(r, 15, 42.0, sun(r, lambda: 0))
    assert not r.on


def test_solar_mode_does_not_start_below_the_threshold(rig):
    r = rig(40, solar=True, price=False)
    simulate(r, 20, 40.0, sun(r, lambda: 450))
    assert not r.on


# 5. Manual heating

def test_manual_heating_ends_when_the_tank_is_already_warm(rig):
    r = rig(54.5)
    r.c.manual_heat_enabled = True
    r.tick(10)
    assert not r.c.manual_heat_enabled and not r.on


def test_manual_heating_runs_until_the_tank_is_warm(rig):
    r = rig(45, price=False)
    r.c.manual_heat_enabled = True
    r.tick(10)
    assert r.on
    r.set(temp=54)
    r.tick(2)
    assert not r.c.manual_heat_enabled and not r.on


# 6. Anti-block run

def test_anti_block_runs_every_time(rig):
    r = rig(56)
    minutes = []
    for _ in range(4):
        r.skip(days=4)
        count = 0
        for _ in range(15):
            r.tick()
            count += r.on
        minutes.append(count)
    assert minutes == [5, 5, 5, 5]


# 7. Predictive heating

def day(date, condition):
    return {"datetime": f"2026-12-{date}T00:00:00+01:00", "condition": condition}


def test_after_midnight_the_coming_day_counts(rig):
    r = rig(54, hour=2)
    r.weather = [day(20, "sunny"), day(21, "rainy")]
    r.tick()
    assert r.c._sunny_ahead


def test_in_the_evening_tomorrow_counts(rig):
    r = rig(54, hour=20)
    r.weather = [day(20, "sunny"), day(21, "rainy")]
    r.tick()
    assert not r.c._sunny_ahead


def test_forecast_day_is_read_in_local_time(rig):
    r = rig(54, hour=2)
    r.weather = [
        {"datetime": "2026-12-19T23:00:00+00:00", "condition": "sunny"},
        {"datetime": "2026-12-20T23:00:00+00:00", "condition": "rainy"},
    ]
    r.tick()
    assert r.c._sunny_ahead


# 8. Setpoint and mode changes during a session

def two_showers(rig):
    """A shower at 03:00 needing 45 °C, then one at 04:00 needing 50 °C."""
    r = rig(40, showers=[("03:00", 45), ("04:00", 50)])
    r.prices(lambda h: 0.3 if h < 14 else 0.5)
    return r


def test_setpoint_follows_a_new_target_in_the_same_mode(rig):
    r = two_showers(rig)
    r.tick(20)
    assert r.setpoints == [45] and r.c.active_mode == "schedule"
    r.set(temp=44)
    r.tick(5)
    assert r.setpoints == [45, 50] and r.c.active_mode == "schedule"


def test_clamped_setpoint_is_not_sent_every_minute(rig):
    r = two_showers(rig)
    r.sensors["setpoint"].attributes["min"] = 55
    r.tick(20)
    assert r.setpoints == [55]


def test_mode_change_right_after_the_start_reaches_the_boiler(rig):
    r = rig(40, price=False, solar=True, boost=True)
    r.set(surplus=5000)
    r.tick(2)
    assert r.sensors["eheater"].state == "on" and r.setpoints[-1] == 65
    r.c.boost_mode_enabled = False
    r.tick()
    assert r.c.active_mode == "solar"
    assert r.sensors["eheater"].state == "off" and r.setpoints[-1] == 55


def test_normal_setpoint_is_restored_when_boost_ends_right_after_the_start(rig):
    r = rig(57, price=False, boost=True)
    r.set(surplus=5000)
    r.tick(2)
    assert r.on and r.setpoints[-1] == 65
    r.c.boost_mode_enabled = False
    r.tick(10)
    assert not r.on and r.setpoints[-1] == 55


# 11. The plan on display is the plan that runs

def cheapest_around(hour):
    return lambda h: 0.30 + 0.01 * abs(h % 24 - hour)


def test_shown_plan_starts_when_the_pump_will_start(rig):
    """A tank at 47 °C is topped up at 02:00, before the shower plan opens at 05:00."""
    r = rig(47, hour=0, showers=[("17:00", 50)])
    r.prices(cheapest_around(2))
    data = r.tick()
    shown = data["planned_heating_slots"][0]
    assert data["next_heating"] == shown
    while not r.on:
        started = CLOCK[0]
        r.tick()
    assert started.isoformat() == shown


def test_shower_slots_after_the_top_up_are_not_shown(rig):
    r = rig(47, hour=0, showers=[("17:00", 50)])
    r.prices(cheapest_around(2))
    hours = [slot[11:13] for slot in r.tick()["planned_heating_slots"]]
    assert hours and max(hours) < "05"


def test_shower_slots_before_the_top_up_stay_visible(rig):
    r = rig(47, hour=14, showers=[("17:00", 50)])
    r.prices(lambda h: 0.4 if h < 22 else 0.2)
    data = r.tick()
    assert data["planned_heating_slots"][0][11:13] < "17"
    assert data["next_heating"] is None or data["next_heating"][11:13] < "17"


# 12. Margin before the shower

def test_planned_heating_ends_a_quarter_hour_before_the_shower(rig):
    r = rig(47, hour=14, showers=[("17:00", 50)])
    r.quarter_prices(lambda t: 0.20 if t.hour == 16 and t.minute >= 15 else 0.40)
    now = CLOCK[0]
    slots, minutes = r.c._plan_for_deadline(now, now.replace(hour=17), 51.0, 47.0)
    assert slots and max(slots) + timedelta(minutes=minutes) <= now.replace(hour=16, minute=45)


# 13. Consecutive block

def test_consecutive_block_takes_what_is_left_when_the_window_is_short(rig):
    r = rig(47)
    prices = [(CLOCK[0] + timedelta(minutes=15 * q), 0.3) for q in range(3)]
    assert r.c._select_slots(prices, 5, 15, consecutive=True, running=False) == [t for t, _ in prices]


def test_consecutive_block_falls_back_to_loose_slots_across_a_gap_in_the_feed(rig):
    r = rig(47)
    prices = [(CLOCK[0] + timedelta(minutes=15 * q), 0.3) for q in (0, 1, 2, 4, 5)]
    assert len(r.c._select_slots(prices, 4, 15, consecutive=True, running=False)) == 4


# 14. Setpoint outside the boiler's range

def warnings(caplog):
    return [rec.getMessage() for rec in caplog.records if rec.levelno >= logging.WARNING]


def test_raising_the_target_to_the_boiler_minimum_is_not_a_warning(rig, caplog):
    r = rig(45)
    r.sensors["setpoint"].attributes["min"] = 55
    asyncio.run(r.c._set_target_temp(50))
    assert r.setpoints == [55] and not warnings(caplog)


def test_a_target_above_the_boiler_maximum_is_a_warning(rig, caplog):
    r = rig(45)
    asyncio.run(r.c._set_target_temp(80))
    assert r.setpoints == [70] and warnings(caplog)


# 15. Legionella switched off during a run

def test_legionella_switched_off_during_a_run_is_cancelled(rig, caplog):
    r = rig(50, hour=13, legionella=True, price=False)
    r.tick(10)
    assert r.on and r.c.active_mode == "legionella"
    r.c.legionella_mode_enabled = False
    r.tick(10)
    assert not r.on and not r.c._legionella_active
    assert not [n for n in r.notifications if "Legionella" in n]
    caplog.clear()
    r.skip(days=3)
    r.c.legionella_mode_enabled = True
    r.tick()
    assert not warnings(caplog)


# 16. Vacation minimum

def test_vacation_heats_as_soon_as_the_tank_drops_below_its_minimum(rig):
    r = rig(24.5, options={"vacation_min_temp": 25}, price=False)
    r.c.vacation_active = True
    starts, temp = simulate(r, 120, 24.5)
    assert starts == 1 and not r.on and temp > 25 + 3


# 17. Pump switched on outside the integration

def test_pump_switched_on_outside_the_integration_starts_a_new_session(rig):
    r = running_price_session(rig)
    r.set(switch="off")
    r.tick(2)
    r.skip(days=2)
    r.set(switch="on", temp=54.2)
    r.tick(3)
    assert r.c._session_start >= CLOCK[0] - timedelta(minutes=5)
    assert not r.c._heat_up_samples


# 18. Shower plan and price mode hand over without fighting

def test_shower_plan_leaves_a_running_price_session_alone(rig):
    """At 05:00 the shower is 12 hours away and the hour is cheap for it too."""
    r = rig(40, hour=4, showers=[("17:00", 50)])
    r.prices(cheapest_around(5))
    starts, _ = simulate(r, 180, 40.0)
    assert starts == 1 and r.setpoints == [55] and not r.on


def test_cold_tank_at_night_heats_on_price_without_a_preheat_session(rig):
    r = rig(32, hour=2, showers=[("17:00", 50)])
    r.prices(cheapest_around(2))
    starts, _ = simulate(r, 300, 32.0)
    assert starts == 1 and r.setpoints == [55] and not r.on


def test_session_handed_from_shower_plan_to_price_is_one_session(rig):
    r = rig(44, hour=6, showers=[("17:00", 50)])
    r.prices(cheapest_around(6))
    starts, _ = simulate(r, 180, 44.0)
    assert starts == 1 and not r.on
    assert len([n for n in r.notifications if n.startswith("Boiler klaar")]) == 1
    assert r.c._heat_up_samples[0] > 90


# 19. Start-up lag: the tank sensor stays put for most of an hour after a start

def with_lag(rig, minutes, temp, hour, **kwargs):
    r = rig(temp, hour=hour, **kwargs)
    r.hass.stored["startup_lag_samples"] = [minutes]
    r.restart()
    return r


def test_start_up_lag_is_learned_from_a_session(rig):
    r = rig(45, hour=2)
    r.prices(lambda h: 0.3)
    simulate(r, 240, 45.0, lag=50)
    assert len(r.c._lag_samples) == 1 and 50 <= r.c._lag_samples[0] <= 58


def test_plan_reserves_the_start_up_lag(rig):
    r = with_lag(rig, 55, 47, hour=0)
    r.quarter_prices(lambda t: 0.3)
    # 47 -> 55 °C along the curve is 85 minutes, plus 55: ten quarters, not six
    assert len(r.tick()["planned_heating_slots"]) == 10


def test_running_session_counts_only_what_is_left_of_the_lag(rig):
    r = with_lag(rig, 55, 45, hour=2)
    r.prices(lambda h: 0.3)
    simulate(r, 40, 45.0, lag=60)
    assert r.on and r.c._startup_lag_minutes(CLOCK[0], running=True) == 15
    simulate(r, 30, 45.0, lag=0)
    assert r.c._startup_lag_minutes(CLOCK[0], running=True) == 0


def test_emergency_start_leaves_room_for_the_start_up_lag(rig):
    """Price cap blocks the plan, so only the emergency start can save this shower."""
    r = with_lag(rig, 55, 47, hour=15, options={"price_threshold_eur": 0.1}, showers=[("17:00", 50)])
    _, temp = simulate(r, 120, 47.0, lag=55)
    assert temp >= 49


def test_shower_warning_counts_the_start_up_lag(rig):
    r = with_lag(rig, 55, 47, hour=16, options={"price_threshold_eur": 0.1}, showers=[("17:00", 50)])
    r.tick()
    assert [n for n in r.notifications if "niet op tijd warm" in n]


def shower_then_tonight(t):
    """Cheapest for the 17:00 shower before noon; for the top-up to 55 °C only 22:00-23:30."""
    if t.day == 20 and 10 <= t.hour < 12:
        return 0.30 if t.hour * 60 + t.minute < 11 * 60 + 45 else 0.31
    if t.day == 20 and (t.hour == 22 or (t.hour == 23 and t.minute < 30)):
        return 0.20
    return 0.45


def stopped_at_the_shower_target(rig):
    """A shower session from 46 °C stops at 49 °C around 11:27; the top-up waits for tonight."""
    r = with_lag(rig, 55, 46, hour=10, showers=[("17:00", 50)])
    r.quarter_prices(shower_then_tonight)
    starts, _ = simulate(r, 90, 46.0, lag=55)
    assert starts == 1 and not r.on
    return r


def test_no_restart_right_after_a_stop_on_a_tank_just_heated(rig):
    """Right after a session the water is stirred and a restart shows a rise within
    minutes. Counting the start-up time anyway asked for more quarters than tonight
    has, so the pump went back on five minutes after it stopped."""
    r = stopped_at_the_shower_target(rig)
    r.set(temp=49.0)
    for _ in range(30):
        r.tick()
        assert not r.on


def stopped_before(rig, temp, stop_temp, **ago):
    """A tank at `temp` with nothing drawn off since the pump stopped at `stop_temp`."""
    r = with_lag(rig, 55, temp, hour=12, price=False)
    r.hass.stored.update(mixed_since=(CLOCK[0] - timedelta(**ago)).isoformat(), mixed_temp=stop_temp)
    r.restart()
    r.tick()
    assert r.c._startup_lag_minutes(CLOCK[0], running=False) == 0
    return r


def test_water_drawn_off_after_a_stop_brings_the_start_up_time_back(rig):
    r = stopped_at_the_shower_target(rig)
    r.set(temp=49.0)
    r.restart()
    r.tick()
    assert r.c._startup_lag_minutes(CLOCK[0], running=False) == 0
    r.set(temp=45.0)
    r.tick()
    assert r.c._startup_lag_minutes(CLOCK[0], running=False) > 50


def test_a_quick_fall_is_a_draw_off_whatever_the_loss_is_thought_to_be(rig):
    """With the loss assumed at 0.5 °C/h where it is 0.3, ten hours of standing still
    left room for another 2 °C of hot water: a short shower went unnoticed."""
    r = stopped_before(rig, 50, stop_temp=53.0, hours=10)
    for temp in (49.7, 49.4, 49.1, 48.8, 48.5):
        r.set(temp=temp)
        r.tick(5)
    assert r.c._startup_lag_minutes(CLOCK[0], running=False) > 50


def test_small_draw_offs_add_up_to_a_draw_off(rig):
    """Washing up takes a few tenths at a time, never a quick fall."""
    r = stopped_before(rig, 53, stop_temp=53.0, minutes=0)
    temp = 53.0
    for _ in range(4):
        temp = stand(r, 60, temp - 0.6)
    assert r.c._startup_lag_minutes(CLOCK[0], running=False) > 50


def test_settling_after_a_stop_is_not_a_draw_off(rig):
    """The quickest fall in ten days without water drawn off: 0.8 °C in half an hour."""
    r = stopped_before(rig, 53, stop_temp=53.0, minutes=0)
    stand(r, 45, 53.0, lambda minute: 0.65 / 30)
    assert r.c._startup_lag_minutes(CLOCK[0], running=False) == 0


def test_the_dip_of_a_short_run_is_not_a_draw_off(rig):
    """At a start the pump stirs up cold water, and the reading drops by up to 0.9 °C."""
    r = stopped_before(rig, 52, stop_temp=52.5, hours=2)
    r.c.manual_heat_enabled = True
    r.set(temp=51.1)
    r.tick(12)
    assert r.on
    r.c.manual_heat_enabled = False
    stand(r, 15, 51.1, lambda minute: 0.02)
    assert not r.on and r.c._startup_lag_minutes(CLOCK[0], running=False) == 0


def test_a_start_on_a_tank_just_heated_teaches_no_start_up_time(rig):
    r = stopped_at_the_shower_target(rig)
    r.c.manual_heat_enabled = True
    simulate(r, 30, 49.0)
    assert r.on and min(r.c._lag_samples) > 50


def test_a_shower_in_the_start_up_time_teaches_no_start_up_time(rig):
    """The pump had been heating for half an hour when that cold water came in."""
    r = rig(50, price=False)
    r.c.manual_heat_enabled = True
    simulate(r, 30, 50.0, lag=60)
    simulate(r, 60, 45.0, lag=20)
    assert r.on and not r.c._lag_samples


def test_a_shower_late_in_a_session_leaves_cold_water_in_the_tank(rig):
    """The first 0.1 °C up after a shower counted as a stirred tank, with the cold water
    still at the bottom: the next plan then left out the start-up time."""
    r = with_lag(rig, 55, 45, hour=2, price=False)
    r.c.manual_heat_enabled = True
    _, temp = simulate(r, 125, 45.0, lag=55)
    simulate(r, 10, temp - 7, lag=60)
    simulate(r, 1, temp - 6.9)
    r.c.manual_heat_enabled = False
    r.tick()
    assert not r.on and r.c._startup_lag_minutes(CLOCK[0], running=False) > 50


# 20. Summer time: on 28 March 2027 the clock jumps from 02:00 to 03:00

AMSTERDAM = ZoneInfo("Europe/Amsterdam")


def test_time_to_a_shower_across_the_switch_to_summer_time(rig, clock):
    r = rig(54, showers=[("17:00", 50)])
    clock[0] = datetime(2027, 3, 28, 0, 30, tzinfo=AMSTERDAM)
    (shower, _), *_ = r.c._upcoming_showers(clock[0], r.entry.options["shower_schedules"], 55)
    assert shower - clock[0] == timedelta(hours=15, minutes=30)


def test_shower_warning_across_the_switch_to_summer_time(rig, clock):
    """At 01:40 a 03:00 shower is 20 minutes away, not 80: 31 minutes of heating is too late."""
    r = rig(47, showers=[("03:00", 50)], price=False)
    clock[0] = datetime(2027, 3, 28, 1, 40, tzinfo=AMSTERDAM)
    r.c._last_pump_run = clock[0]
    r.tick()
    assert [n for n in r.notifications if "niet op tijd warm voor 03:00" in n]


# 21. COP: only heat the tank sensor can see counts

def metered_run(r, lag, temp=45.0, steps=False, unreported=0.0, restart_at=None, shower_at=None, power=True):
    """Manual run to 54 °C with the plug metering the pump. Returns the session COP after every minute.

    The pump draws 360 W while the sensor sits still for `lag` minutes (it heats
    the cold water below the sensor first), then 450 W while the sensor rises
    0.1 °C a minute. With steps the meter reports in 0.1 kWh steps like the plug,
    which still had `unreported` kWh from before the start to report. Home Assistant
    restarts after `restart_at` minutes of heating; a shower after `shower_at` minutes
    takes 5 °C off and brings the lag back. Without power there is only the meter.
    """
    r.c.manual_heat_enabled = True
    meter, shown = 100.0 + unreported, 100.0
    on_for, seen = 0, []
    while not (on_for and not r.on):
        watts = 2
        if r.on:
            on_for += 1
            if on_for == shower_at:
                temp, lag = temp - 5, on_for + lag
            watts = 360 if on_for <= lag else 450
            meter += watts / 60_000
            temp += 0.1 if on_for > lag else 0.0
        if not steps or meter - shown >= 0.1:
            shown = meter
        r.set(temp=round(temp, 1), power=watts if power else "unavailable", meter=round(shown, 4))
        if r.on and on_for == restart_at:
            r.restart()
        seen.append(r.tick()["session_cop"])
    return seen


def stood_still(r):
    """The tank nine hours after a stop at 47 °C, with nothing drawn off since."""
    r.hass.stored.update(mixed_since=(CLOCK[0] - timedelta(hours=9)).isoformat(), mixed_temp=47.0)
    r.restart()
    return r


def test_start_up_time_leaves_the_cop_as_it_is(rig):
    """In the start-up time the pump heats the cold water below the sensor, heat the
    sensor cannot see. Counting that hour's electricity without its heat put a night
    session at a COP of 2.58 that ran at about 3."""
    straight = metered_run(rig(45, price=False), lag=0)[-1]
    lagging = metered_run(rig(45, price=False), lag=60)[-1]
    assert straight and lagging == pytest.approx(straight, abs=0.01)


def test_start_up_time_after_hours_of_standing_still_leaves_the_cop_as_it_is(rig):
    """Cold water collects below the sensor without a draw-off too: after 2.5 to 23 hours
    of standing still the reading took 17 to 57 minutes to rise. Those minutes counted,
    and put the session of 19 December 23:00 at a COP of 1.18."""
    straight = metered_run(stood_still(rig(45, price=False)), lag=0)[-1]
    lagging = metered_run(stood_still(rig(45, price=False)), lag=57)[-1]
    assert straight and lagging == pytest.approx(straight, abs=0.01)


def test_a_shower_during_a_session_leaves_the_cop_as_it_is(rig):
    """The heat of those minutes leaves with the hot water, and the cold water that takes
    its place has to be heated before the sensor moves again."""
    straight = metered_run(rig(45, price=False), lag=30)[-1]
    showered = metered_run(rig(45, price=False), lag=30, shower_at=70)[-1]
    assert straight and showered == pytest.approx(straight, abs=0.05)


def test_a_restart_in_the_start_up_time_leaves_the_cop_as_it_is(rig):
    straight = metered_run(rig(45, price=False), lag=60)[-1]
    restarted = metered_run(rig(45, price=False), lag=60, restart_at=20)[-1]
    assert straight and restarted == pytest.approx(straight, abs=0.02)


@pytest.mark.parametrize("shower_at", [None, 2])
def test_hours_of_heating_without_any_rise_show_in_the_cop(rig, shower_at):
    """Start-up time takes three hours at most. A pump that runs on without warming the
    tank has a fault, and that must not stay out of the COP as well."""
    cop = metered_run(rig(45, price=False), lag=300, shower_at=shower_at)[-1]
    assert cop is not None and cop < 1


def test_start_up_time_leaves_the_cop_as_it_is_without_a_power_sensor(rig):
    """Its share was taken from the power reading only, so without one nothing was left out."""
    straight = metered_run(rig(45, price=False), lag=0)[-1]
    lagging = metered_run(rig(45, price=False), lag=60, power=False)[-1]
    assert straight and lagging == pytest.approx(straight, abs=0.02)


def test_session_cop_waits_until_it_means_something(rig):
    """The session COP read 0.3 to 0.7 for the first hour of every night session. And
    the plug reports in 0.1 kWh steps: just after the start-up time only a few
    hundredths of a kWh are left to divide the heat by."""
    seen = metered_run(rig(45, price=False), lag=60, steps=True, unreported=0.08)
    final = seen[-1]
    assert all(cop is None for cop in seen[:61])
    assert all(final / 2 <= cop <= final * 2 for cop in seen if cop is not None)


# 22. Standing loss: learned from a stirred tank only

K = 0.007  # °C/h per °C above the 18 °C around the tank: 0.26 °C/h at 55 °C


def settling(minute):
    """Right after a stop the stirred water settles: the reading falls 0.5 °C in half an hour."""
    return 0.5 / 30 if minute < 30 else 0.0


def stirred_stop(rig):
    """A manual run to 54 °C: its heat reaches the sensor and nothing is drawn off."""
    r = rig(52, price=False)
    metered_run(r, lag=0, temp=52.0)
    assert not r.on and r.c._mixed_at is not None
    return r


def kinked(temp):
    """The Airwell's sensor: around 48.5, 52.5 °C and so on it moves twice as fast as elsewhere."""
    cycles, above = divmod(temp, 4)
    return 4 * cycles + (1.75 * above if above < 4 / 7 else 1 + 0.875 * (above - 4 / 7))


def stand(r, minutes, temp, fall=lambda minute: 0.0, sensor=lambda temp: temp):
    """Leave the tank alone: it cools towards 18 °C, plus `fall`, read in 0.1 °C steps."""
    for minute in range(minutes):
        temp -= K * (temp - 18) / 60 + fall(minute)
        r.set(temp=round(sensor(temp), 1), power=2)
        r.tick()
    return temp


def test_standing_loss_is_learned_from_a_stirred_tank(rig):
    """After a stop the reading falls 0.5 °C in half an hour while the stirred water
    settles, and the Airwell reports in 0.1 °C steps: over half-hour windows those
    read as either no loss at all or twice the real one."""
    r = stirred_stop(rig)
    stand(r, 270, 54.0, settling)
    assert r.tick()["learned_loss_rate"] == pytest.approx(K * 37, rel=0.1)


def test_cold_water_creeping_up_after_a_draw_off_is_not_standing_loss(rig):
    """After a shower the sensor fell 0.6-0.7 °C/h all night while the tank lost about
    0.17 °C/h, and the learned loss went from 0.38 to 1.04 °C/h."""
    r = stirred_stop(rig)
    temp = stand(r, 270, 54.0, settling)
    temp = stand(r, 10, temp, lambda minute: 0.3)
    stand(r, 480, temp, lambda minute: 0.65 / 60)
    assert r.tick()["learned_loss_rate"] == pytest.approx(K * 37, rel=0.1)


def test_kinks_in_the_sensor_even_out_in_the_learned_loss(rig):
    """One in four degrees reads as 0.5 °C/h, the others as 0.25, on a tank that loses
    0.30. The median jumped between the two: 0.24 to 0.49 °C/h within ten days."""
    r = stirred_stop(rig)
    stand(r, 1080, 53.7, settling, kinked)
    assert r.tick()["learned_loss_rate"] == pytest.approx(K * 37, rel=0.05)


def test_losses_learned_with_draw_offs_in_them_are_dropped_once(rig):
    """Up to 1.2.102 a draw-off was learned as standing loss, up to 1.29 °C/h. Carried
    over, those samples would hide the real loss for days after the update."""
    r = rig(52, price=False)
    r.hass.stored["loss_samples"] = [0.028] * 10
    r.restart()
    assert r.tick()["learned_loss_rate"] is None


def test_learned_standing_loss_survives_a_restart(rig):
    r = stirred_stop(rig)
    stand(r, 270, 54.0, settling)
    learned = r.tick()["learned_loss_rate"]
    r.restart()
    assert learned and r.tick()["learned_loss_rate"] == learned


def test_heating_on_after_a_shower_in_the_start_up_time_stirs_the_tank(rig):
    """On 12 and 20 December someone showered in the start-up time. Those sessions went on
    to 54 °C, but still counted as never having stirred the tank: nothing was learned."""
    r = rig(50, price=False)
    r.c.manual_heat_enabled = True
    simulate(r, 10, 50.0, lag=60)
    _, temp = simulate(r, 40, 45.0, lag=60)
    while r.on:
        _, temp = simulate(r, 1, temp)
    stand(r, 270, temp, settling)
    assert r.tick()["learned_loss_rate"] == pytest.approx(K * 37, rel=0.1)


# 23. Costs: a missing price

def test_a_missing_price_costs_what_the_last_one_did(rig):
    """The price sensor drops out now and then, also across a restart. Those minutes
    were booked at EUR 0: the pump still ran, so they cost what the last known price
    said."""
    r = rig(45, price=False)
    r.c.manual_heat_enabled = True
    r.tick()
    meter = 100.0
    for minute in range(30):
        meter += 0.0075
        r.set(meter=round(meter, 4), power=450, price=0.3 if minute < 10 else "unavailable")
        if minute == 20:
            r.restart()
        data = r.tick()
    assert r.on
    assert data["session_cost"] == pytest.approx(0.3 * 0.0075 * 30, abs=0.001)


def test_no_costs_without_a_price_sensor(rig):
    """After the price sensor was removed from the settings, its last price stayed in use."""
    r = rig(45, price=False)
    r.tick()
    del r.entry.data["dynamic_price_sensor"]
    r.restart()
    assert metered_run(r, lag=0)[-1]
    assert r.c._last_session["cost"] == 0
