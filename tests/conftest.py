"""Runs the integration against small stand-ins for Home Assistant, so no HA install is needed."""
import asyncio
import importlib
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.dont_write_bytecode = True
# One loop for every tick: on Windows each new one takes a pair of network ports, and
# with asyncio.run per simulated minute a few test runs used up all 16384 of them.
LOOP = asyncio.new_event_loop()
TZ = timezone(timedelta(hours=1))
CLOCK = [datetime(2026, 12, 20, 1, 0, tzinfo=TZ)]
CURVE = {15: 13.4, 20: 8.9, 25: 8.1, 30: 7.8, 35: 8.4, 40: 7.8, 45: 5.7, 50: 5.6, 55: 9.0, 60: 4.6}


class FakeDataUpdateCoordinator:
    def __class_getitem__(cls, _item):
        return cls

    def __init__(self, hass, *_args, **_kwargs):
        self.hass = hass
        self.base_shutdown = False

    async def async_shutdown(self):
        self.base_shutdown = True


class FakeStore:
    """Keeps the saved dict on hass, so a second coordinator can load it like after a restart."""

    def __init__(self, hass, *_args):
        self.hass = hass

    async def async_load(self):
        return self.hass.stored

    async def async_save(self, data):
        self.hass.stored = dict(data)


class _Flow:
    def __init_subclass__(cls, **_kwargs):
        pass

    def async_create_entry(self, title, data):
        return {"title": title, "data": data}

    def async_show_form(self, step_id, data_schema):
        return {"step_id": step_id, "data_schema": data_schema}


class _Marker(str):
    """vol.Optional / vol.Required: a key that remembers its description."""

    def __new__(cls, key, default=None, description=None):
        obj = super().__new__(cls, key)
        obj.description = description
        return obj


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod


def _any(*_args, **_kwargs):
    return None


_module("voluptuous", Optional=_Marker, Required=_Marker, Schema=lambda fields: fields)
_module("homeassistant")
_module("homeassistant.config_entries", ConfigEntry=object, ConfigFlow=_Flow, OptionsFlow=_Flow)
_module("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
_module("homeassistant.exceptions", HomeAssistantError=Exception, ConfigEntryNotReady=Exception)
_module("homeassistant.helpers")
_module("homeassistant.helpers.storage", Store=FakeStore)
_module("homeassistant.helpers.update_coordinator", DataUpdateCoordinator=FakeDataUpdateCoordinator)
_module(
    "homeassistant.helpers.selector",
    SelectSelectorMode=types.SimpleNamespace(LIST="list"),
    NumberSelectorMode=types.SimpleNamespace(BOX="box"),
    **{n: _any for n in (
        "EntitySelector", "EntitySelectorConfig", "NumberSelector", "NumberSelectorConfig", "TextSelector",
        "TimeSelector", "SelectSelector", "SelectSelectorConfig", "SelectOptionDict", "BooleanSelector",
    )},
)
_module("homeassistant.util", dt=types.SimpleNamespace(now=lambda: CLOCK[0]))

sys.path.insert(0, str(Path(__file__).parents[1] / "custom_components"))
coordinator_module = importlib.import_module("heatpump_dhw.coordinator")


class State:
    def __init__(self, value, **attributes):
        self.state = str(value)
        self.attributes = attributes


class Rig:
    """One simulated installation: sensors, boiler, stored data and the coordinator."""

    def __init__(self, temp, hour=1, options=None, showers=(), **modes):
        CLOCK[0] = datetime(2026, 12, 20, hour, 0, tzinfo=TZ)
        self.sensors = {
            "temp": State(temp), "switch": State("off"), "setpoint": State(55, min=20, max=70),
            "price": State(0.3), "power": State(2), "surplus": State(0), "meter": State(100),
            "eheater": State("off"),
        }
        self.setpoints = []
        self.weather = []
        self.notifications = []
        self.hass = types.SimpleNamespace(
            states=types.SimpleNamespace(get=self.sensors.get),
            services=types.SimpleNamespace(async_call=self._call),
            stored={
                "storage_version": 2,
                "last_pump_run": CLOCK[0].isoformat(),
                "heat_rate_by_temp": {str(k): [v] for k, v in CURVE.items()},
                **{f"{m}_mode_enabled": modes.get(m, m == "price") for m in ("solar", "price", "boost", "legionella")},
            },
        )
        self.entry = types.SimpleNamespace(
            data={
                "boiler_temp_sensor": "temp", "heatpump_switch": "switch", "target_temp_entity": "setpoint",
                "dynamic_price_sensor": "price", "power_sensor": "power", "pv_surplus_sensor": "surplus",
                "energy_meter_sensor": "meter", "weather_entity": "weather.home", "eheater_switch": "eheater",
                "notify_service": "notify.phone",
            },
            options={
                "normal_temp": 55, "boiler_setpoint_offset": 5,
                "shower_schedules": [{"days": list(range(7)), "temp": t, "time": at} for at, t in showers],
                **(options or {}),
            },
        )
        self.restart()

    async def _call(self, domain, service, data, **_kwargs):
        entity = data.get("entity_id")
        if domain == "notify":
            self.notifications.append(data["message"])
        elif service in ("turn_on", "turn_off"):
            self.sensors[entity] = State(service[5:])
        elif service == "set_value":
            self.sensors[entity] = State(data["value"], **self.sensors[entity].attributes)
            self.setpoints.append(data["value"])
        elif service == "get_forecasts":
            return {"weather.home": {"forecast": self.weather}}

    def restart(self):
        self.c = coordinator_module.DHWCoordinator(self.hass, self.entry)
        LOOP.run_until_complete(self.c.async_setup())

    def set(self, **values):
        for name, value in values.items():
            self.sensors[name] = State(value, **self.sensors[name].attributes)

    def prices(self, by_hour):
        start = datetime(2026, 12, 20, 0, tzinfo=TZ)
        self.sensors["price"] = State(0.3, forecast=[
            {"datetime": (start + timedelta(hours=h)).isoformat(), "electricity_price": int(by_hour(h) * 1e7)}
            for h in range(48)
        ])

    def quarter_prices(self, price_at):
        """Zonneplan's quarter-hourly feed; price_at gets the start of each quarter."""
        start = datetime(2026, 12, 20, 0, tzinfo=TZ)
        quarters = (start + timedelta(minutes=15 * q) for q in range(192))
        self.sensors["price"] = State(0.3, forecast=[
            {"start_date": t.isoformat(), "price_tax_included": {"amount": int(price_at(t) * 1e7)}}
            for t in quarters
        ])

    @property
    def on(self):
        return self.sensors["switch"].state == "on"

    def tick(self, count=1):
        for _ in range(count):
            data = LOOP.run_until_complete(self.c._async_update_data())
            CLOCK[0] += timedelta(minutes=1)
        return data

    def skip(self, **delta):
        CLOCK[0] += timedelta(**delta)


@pytest.fixture
def rig():
    return Rig


@pytest.fixture
def clock():
    return CLOCK
