import asyncio
import importlib
import json
import types
from pathlib import Path

config_flow = importlib.import_module("heatpump_dhw.config_flow")
ROOT = Path(__file__).parents[1]


def flow(data, options):
    return config_flow.DHWOptionsFlow(types.SimpleNamespace(data=data, options=options))


# 10. A sensor can be cleared again

def test_cleared_sensor_overrides_the_one_from_setup():
    f = flow({"energy_meter_sensor": "sensor.meter"}, {"normal_temp": 55, "ambient_temp_sensor": "sensor.attic"})
    saved = asyncio.run(f.async_step_thresholds({"dynamic_price_sensor": "sensor.price"}))["data"]
    assert saved["energy_meter_sensor"] is None
    assert saved["ambient_temp_sensor"] is None
    assert saved["dynamic_price_sensor"] == "sensor.price"
    assert saved["normal_temp"] == 55


def test_form_suggests_only_sensors_that_are_set():
    f = flow({"energy_meter_sensor": "sensor.meter"}, {"ambient_temp_sensor": None})
    fields = {str(k): k.description for k in asyncio.run(f.async_step_thresholds())["data_schema"]}
    assert fields["energy_meter_sensor"] == {"suggested_value": "sensor.meter"}
    assert not fields["ambient_temp_sensor"]


# 9. No options that do nothing

def test_options_without_effect_are_gone():
    fields = {str(k) for k in asyncio.run(flow({}, {}).async_step_thresholds())["data_schema"]}
    assert not fields & {"cheap_hours", "price_window_hours"}


def test_every_threshold_field_has_a_label():
    fields = {str(k) for k in asyncio.run(flow({}, {}).async_step_thresholds())["data_schema"]}
    for name in ("strings.json", "translations/nl.json", "translations/en.json"):
        text = json.loads((ROOT / "custom_components/heatpump_dhw" / name).read_text("utf-8"))
        labels = set(text["options"]["step"]["thresholds"]["data"])
        assert fields <= labels and not labels & {"cheap_hours", "price_window_hours"}, name
