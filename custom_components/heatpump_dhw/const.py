"""Constants for the Heat Pump DHW integration."""

DOMAIN = "heatpump_dhw"
PLATFORMS = ["sensor", "switch", "number"]

# Config keys — hardware sensors
CONF_BOILER_TEMP_SENSOR = "boiler_temp_sensor"
CONF_POWER_SENSOR = "power_sensor"
CONF_ENERGY_METER_SENSOR = "energy_meter_sensor"

# Config keys — hardware controls
CONF_TARGET_TEMP_ENTITY = "target_temp_entity"
CONF_HEATPUMP_SWITCH = "heatpump_switch"
CONF_EHEATER_SWITCH = "eheater_switch"
CONF_EHEATER_SETPOINT_ENTITY = "eheater_setpoint_entity"
# Config keys — grid/solar sensors
CONF_PV_SURPLUS_SENSOR = "pv_surplus_sensor"
CONF_DYNAMIC_PRICE_SENSOR = "dynamic_price_sensor"
CONF_PRICE_FORECAST_SENSOR = "price_forecast_sensor"

# Config keys — optional sensors
CONF_WEATHER_ENTITY = "weather_entity"
CONF_OUTSIDE_TEMP_SENSOR = "outside_temp_sensor"
CONF_AMBIENT_TEMP_SENSOR = "ambient_temp_sensor"  # room the tank stands in
CONF_PRESENCE_SENSOR = "presence_sensor"
CONF_NOTIFY_SERVICE = "notify_service"

# Config keys — shower schedules stored in options
CONF_SHOWER_SCHEDULES = "shower_schedules"

# Options keys — thresholds (stored in config entry options, editable after setup)
OPT_SOLAR_THRESHOLD_W = "solar_threshold_w"
OPT_BOOST_THRESHOLD_W = "boost_threshold_w"
OPT_PRICE_THRESHOLD_EUR = "price_threshold_eur"
OPT_NORMAL_TEMP = "normal_temp"
OPT_BOOST_TEMP = "boost_temp"
OPT_VACATION_MIN_TEMP = "vacation_min_temp"
OPT_LEGIONELLA_TEMP = "legionella_temp"
OPT_LEGIONELLA_DAY = "legionella_day"  # 0=Mon … 6=Sun
OPT_LEGIONELLA_HOUR = "legionella_hour"
OPT_SOLAR_MODE_ENABLED = "solar_mode_enabled"
OPT_PRICE_MODE_ENABLED = "price_mode_enabled"
OPT_BOOST_MODE_ENABLED = "boost_mode_enabled"
OPT_LEGIONELLA_MODE_ENABLED = "legionella_mode_enabled"
OPT_TANK_VOLUME_L = "tank_volume_l"
OPT_ANTI_BLOCK_DAYS = "anti_block_days"
OPT_PREDICTIVE_HEATING = "predictive_heating"  # skip price-mode if the coming day is sunny
OPT_VACATION_ABSENCE_HOURS = "vacation_absence_hours"
OPT_TANK_LOSS_RATE = "tank_loss_rate"
OPT_PRICE_MODE_CONSECUTIVE = "price_mode_consecutive"
OPT_BOILER_SETPOINT_OFFSET = "boiler_setpoint_offset"
OPT_PREHEAT_TEMP = "preheat_temp"

# Default option values
DEFAULT_SOLAR_THRESHOLD_W = 500
DEFAULT_BOOST_THRESHOLD_W = 2000
# Price cap for price-driven heating, 0 = no cap. This shipped as 0,08 while no
# code read the option, so that value was never a deliberate choice; switching
# the default off keeps a fresh install from silently refusing to heat.
DEFAULT_PRICE_THRESHOLD_EUR = 0.0
DEFAULT_NORMAL_TEMP = 55.0
DEFAULT_BOOST_TEMP = 65.0
DEFAULT_VACATION_MIN_TEMP = 40.0
DEFAULT_LEGIONELLA_TEMP = 65.0
DEFAULT_LEGIONELLA_DAY = 6  # Sunday
DEFAULT_LEGIONELLA_HOUR = 13  # 13:00
DEFAULT_TANK_VOLUME_L = 200.0
DEFAULT_ANTI_BLOCK_DAYS = 3
DEFAULT_PREDICTIVE_HEATING = True
DEFAULT_VACATION_ABSENCE_HOURS = 24
DEFAULT_TANK_LOSS_RATE = 0.5
DEFAULT_AMBIENT_TEMP = 18.0  # assumed ambient (°C) when no outside sensor available
DEFAULT_PRICE_MODE_CONSECUTIVE = False
DEFAULT_BOILER_SETPOINT_OFFSET = 0.0
DEFAULT_PREHEAT_TEMP = 40.0

# Heating modes
MODE_IDLE = "idle"
MODE_SOLAR = "solar"
MODE_PRICE = "price"
MODE_BOOST = "boost"
MODE_SCHEDULE = "schedule"
MODE_LEGIONELLA = "legionella"
MODE_VACATION = "vacation"
MODE_MANUAL = "manual"
MODE_ANTI_BLOCK = "anti_block"

# Storage key for persistent data
STORAGE_KEY = f"{DOMAIN}.data"
STORAGE_VERSION = 1

# How many heat-up samples to keep for rolling average
HEAT_UP_SAMPLE_SIZE = 10

# Minimum temperature considered "hot enough" to stop tracking a session
TEMP_HYSTERESIS = 1.0  # °C below target before we consider heating done

# Smallest rise worth starting the heat pump for, °C. Start and stop used to be
# the same temperature, so standing losses alone caused a ten minute run every
# hour. 3 °C is about half an hour of heating and eight hours of standing loss.
MIN_LIFT_C = 3.0

# Update interval in seconds
UPDATE_INTERVAL = 60

# Largest meter increase that can be real in one cycle. Above this the meter did
# not count but restarted: a Zigbee plug reports 0 kWh while it boots.
# Deliberately generous rather than derived from the appliance's 2,5 kW, because
# such a plug reports in steps of about 0,1 kWh and a missed poll stacks several
# of those — a 0,1 kWh ceiling rejected real consumption. A reset lands two
# orders of magnitude higher (194 kWh), so there is no borderline case.
MAX_METER_DELTA_KWH = 2.0

# A meter this much below its last reading has restarted or was replaced. Lower
# for METER_RESET_CONFIRM_MINUTES on end means replaced; see _usable_meter.
METER_DIP_TOLERANCE_KWH = 0.1
METER_RESET_CONFIRM_MINUTES = 30

# How long a solar or boost session carries on without enough surplus
SURPLUS_STOP_DELAY_MINUTES = 10

# Minimum minutes between switching the heatpump on/off to avoid short cycling
MIN_CYCLE_MINUTES = 5

# Anti-block run duration in minutes
ANTI_BLOCK_RUN_MINUTES = 5

# Safety ceiling for one legionella run: once triggered, heating continues past
# the trigger hour until leg_temp is reached, but never longer than this — in
# case a stuck sensor or hardware fault would otherwise heat indefinitely.
LEGIONELLA_MAX_RUN_MINUTES = 300

# Weather condition strings considered "sunny" for predictive heating
SUNNY_CONDITIONS = {"sunny", "partlycloudy", "clear-night"}

# How often to fetch tomorrow's forecast. A daily forecast barely moves, and the
# fetch is a service call rather than an attribute read, so once an hour is ample.
WEATHER_REFRESH_MINUTES = 60

# Plausible range for an all-in consumer price in €/kWh. Used to pick the scale
# of integer price feeds, which report a fraction of a euro without saying which.
PRICE_PLAUSIBLE_MIN_EUR = 0.01
PRICE_PLAUSIBLE_MAX_EUR = 2.00

# Zonneplan's quarter-hourly feed reports ten-millionths of a euro. Fixed, not
# guessed from the values: below about €0,20 both candidate scales look plausible.
ZONNEPLAN_QUARTER_DIVISOR = 10_000_000.0

# What one extra heat pump start must save, as a sum of €/kWh over the slots it
# moves. Only used for slots shorter than an hour: 0,02 means a separate quarter
# has to be 2 cents cheaper, a separate half hour 1 cent.
START_PENALTY_EUR = 0.02

# Specific heat of water: kJ per kg per °C
WATER_SPECIFIC_HEAT_KJ = 4.186

# Temperature-dependent heat-rate curve learning.
# A heat pump's output drops as the tank approaches setpoint (lower COP at
# higher condensing temperature), so a single flat average °C/h rate
# understates how fast it heats from cold and overstates how fast it heats
# near the target. Bucketing measured rates by water temperature captures
# that curve instead.
HEAT_RATE_BUCKET_SIZE_C = 5.0  # width of each temperature bucket, °C
HEAT_RATE_BUCKET_SAMPLE_SIZE = 5  # rolling samples kept per bucket
HEAT_RATE_SAMPLE_MIN_HOURS = 0.25  # minimum elapsed time (15 min) before committing a sample
HEAT_RATE_SAMPLE_MIN_RATE = 2.0  # °C/h floor for a curve sample; below this the pump was
# throttling, cycling or coasting rather than heating at capacity, and the interval says
# nothing about how fast the tank *can* heat in that band.
DEADLINE_BUFFER_MINUTES = 15.0  # margin between the end of a planned heating
# block and the shower deadline. NOT the heat-up time: the number of slots
# reserved (see _needed_slots) already accounts for how long heating takes.
MIN_HEAT_UP_SAMPLE_MINUTES = 15.0  # ignore "sessions" shorter than this in heat_up_samples;
# they complete instantly because the tank was already at temperature.
# Month/year COP is withheld below this much heating energy: early in a period a
# single 0.1 kWh meter step moves the ratio by 20% or more.
MIN_PERIOD_COP_KWH = 0.5
# Standing loss is learned from a stirred tank only (see _learn_heat_loss).
# After a stop the stirred water settles and the reading falls about 0.5 °C in
# half an hour, which is not loss: learning starts this long after the stop.
LOSS_SETTLE_MINUTES = 60
# The Airwell reports in 0.1 °C steps, so half-hour windows read as no loss or
# as twice the real one. A window runs from one step down to the step this far
# below it, which times the fall to the minute.
LOSS_WINDOW_DROP_C = 0.5
# A window counts once the tank is still stirred this long after it ended: by
# then a draw-off that began inside it has shown.
LOSS_CONFIRM_MINUTES = 30
# A session COP is shown from this much counted electricity. Right after the
# start-up time, which counts on neither side, the meter's last 0.1 kWh step can
# leave a few hundredths of a kWh to divide the heat by.
MIN_SESSION_COP_KWH = 0.3
# A fall this far below the last counted temperature while heating is hot water
# being drawn off, not the start-up dip of a few tenths that a session recovers.
DRAW_OFF_DROP_C = 1.0
# While the pump is off, the same fall within this many minutes is a draw-off: in ten
# days those took at least 1.6 °C, against 0.8 at most for a tank left alone, also
# while the stirred water settles after a stop.
DRAW_OFF_WINDOW_MINUTES = 30
DEFAULT_HEAT_RATE = 5.0  # °C/h fallback when no curve data is learned yet
# Start-up lag: after the pump comes on, the compressor heats the cold water at
# the bottom of the tank first and the sensor stays put, measured at 25–75
# minutes after a draw-off and 17-57 after hours of standing still. The lag ends
# once the sensor is this far above the temperature the session started at, or the
# last draw-off left; a rise of a few tenths is out of reach of sensor noise and
# the start-up dip is recovered by then.
STARTUP_LAG_RISE_C = 0.3
# Longer than this without that rise is not a start-up lag but a fault or a
# long draw-off: it is not learned, and counts in the COP from here on.
STARTUP_LAG_MAX_MINUTES = 180.0
