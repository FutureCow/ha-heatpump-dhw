"""Sensor entities for Heat Pump DHW."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    CURRENCY_EURO,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import DHWCoordinator
from .entity import DHWEntity


@dataclass(frozen=True)
class DHWSensorDescription(SensorEntityDescription):
    data_key: str = ""


SENSORS: tuple[DHWSensorDescription, ...] = (
    DHWSensorDescription(
        key="boiler_temp",
        data_key="boiler_temp",
        name="Boiler temperatuur",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer-water",
    ),
    DHWSensorDescription(
        key="active_mode",
        data_key="active_mode",
        name="Actieve modus",
        icon="mdi:water-boiler",
    ),
    DHWSensorDescription(
        key="status_text",
        data_key="status_text",
        name="Status",
        icon="mdi:information-outline",
    ),
    DHWSensorDescription(
        key="session_kwh",
        data_key="session_kwh",
        name="Sessie energie",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        # No state class on purpose. An energy device class rules out
        # 'measurement', and the alternatives record long-term statistics, which
        # a value that restarts at 0 every session does not deserve: summing it
        # would only reproduce what monthly_kwh and yearly_kwh already track.
        icon="mdi:lightning-bolt",
    ),
    DHWSensorDescription(
        key="session_cost",
        data_key="session_cost",
        name="Sessie kosten",
        native_unit_of_measurement=CURRENCY_EURO,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        icon="mdi:currency-eur",
    ),
    DHWSensorDescription(
        key="monthly_kwh",
        data_key="monthly_kwh",
        name="Maandelijkse energie",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        # Counts up through the month and drops back to ~0 at the rollover, which
        # is exactly what 'total_increasing' describes. It used to be
        # 'measurement', which an energy device class does not allow, so Home
        # Assistant refused to keep a sum and recorded only mean/min/max —
        # leaving the sensor unusable in the energy dashboard.
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        icon="mdi:lightning-bolt",
    ),
    DHWSensorDescription(
        key="monthly_cost",
        data_key="monthly_cost",
        name="Maandelijkse kosten",
        native_unit_of_measurement=CURRENCY_EURO,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        icon="mdi:currency-eur",
    ),
    DHWSensorDescription(
        key="yearly_kwh",
        data_key="yearly_kwh",
        name="Jaarlijkse energie",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        # Same as monthly_kwh: counts up and resets, so 'total_increasing'.
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        icon="mdi:lightning-bolt",
    ),
    DHWSensorDescription(
        key="yearly_cost",
        data_key="yearly_cost",
        name="Jaarlijkse kosten",
        native_unit_of_measurement=CURRENCY_EURO,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        icon="mdi:currency-eur",
    ),
    DHWSensorDescription(
        key="heat_up_duration_min",
        data_key="heat_up_duration_min",
        name="Opwarmtijd (gemiddeld)",
        native_unit_of_measurement="min",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:timer-outline",
    ),
    DHWSensorDescription(
        key="next_heating",
        data_key="next_heating",
        name="Volgende verwarming",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:calendar-clock",
    ),
    DHWSensorDescription(
        key="power_w",
        data_key="power_w",
        name="Huidig vermogen",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:flash",
    ),
    DHWSensorDescription(
        key="surplus_w",
        data_key="surplus_w",
        name="Zonne-overschot",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:solar-power",
    ),
    DHWSensorDescription(
        key="outside_temp",
        data_key="outside_temp",
        name="Buitentemperatuur",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer",
    ),
    DHWSensorDescription(
        key="session_cop",
        data_key="session_cop",
        name="Sessie COP",
        native_unit_of_measurement=None,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heat-pump",
    ),
    DHWSensorDescription(
        key="avg_cop",
        data_key="avg_cop",
        name="Gemiddelde COP",
        native_unit_of_measurement=None,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:chart-line",
    ),
    DHWSensorDescription(
        key="monthly_cop",
        data_key="monthly_cop",
        name="Maandelijkse COP",
        native_unit_of_measurement=None,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:calendar-month",
    ),
    DHWSensorDescription(
        key="yearly_cop",
        data_key="yearly_cop",
        name="Jaarlijkse COP",
        native_unit_of_measurement=None,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:calendar",
    ),
    DHWSensorDescription(
        key="learned_loss_rate",
        data_key="learned_loss_rate",
        name="Gemeten warmteverlies tank",
        native_unit_of_measurement="°C/h",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer-minus",
    ),
    DHWSensorDescription(
        key="learned_heat_rate",
        data_key="learned_heat_rate",
        name="Gemeten verwarmingssnelheid",
        native_unit_of_measurement="°C/h",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer-plus",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DHWCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(DHWSensor(coordinator, desc) for desc in SENSORS)


class DHWSensor(DHWEntity, SensorEntity):
    """A sensor that reads from the coordinator data dict."""

    entity_description: DHWSensorDescription

    def __init__(self, coordinator: DHWCoordinator, description: DHWSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._attr_name = description.name

    @property
    def native_value(self) -> Any:
        if self.coordinator.data is None:
            return None
        value = self.coordinator.data.get(self.entity_description.data_key)
        if value is None:
            return None
        # Timestamp sensors: return datetime object if possible
        if self.entity_description.device_class == SensorDeviceClass.TIMESTAMP and isinstance(value, str):
            from homeassistant.util import dt as dt_util
            return dt_util.parse_datetime(value)
        return value

    @property
    def extra_state_attributes(self) -> dict | None:
        if self.coordinator.data is None:
            return None
        if self.entity_description.key == "next_heating":
            return {"planned_heating_slots": self.coordinator.data.get("planned_heating_slots", [])}
        if self.entity_description.key in ("monthly_cop", "yearly_cop"):
            period = self.entity_description.key.removesuffix("_cop")
            return {
                "thermal_kwh": self.coordinator.data.get(f"{period}_thermal_kwh"),
                "heating_kwh": self.coordinator.data.get(f"{period}_heating_kwh"),
            }
        if self.entity_description.key == "heat_up_duration_min":
            return {
                "startup_lag_min": self.coordinator.data.get("startup_lag_min"),
                "startup_lag_samples": self.coordinator.data.get("startup_lag_samples"),
            }
        if self.entity_description.key == "learned_heat_rate":
            data = self.coordinator.data
            return {
                "curve": data.get("heat_rate_curve", {}),
                "samples_per_bucket": data.get("heat_rate_samples_per_bucket", {}),
                "current_bucket": data.get("heat_rate_current_bucket"),
                "rate_to_target": data.get("heat_rate_to_target"),
                "session_average": data.get("heat_rate_session_average"),
            }
        return None
