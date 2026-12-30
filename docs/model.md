# Which model should I use?

[Back to setup](../README.md) · [Deutsch](model.de.md)

I use **Learn from my PV system**. It starts with the sun and weather. If you have inverter readings, it learns from them inside Home Assistant.

| Model | What it does |
| --- | --- |
| **Learn from my PV system** | Uses your panel angles and inverter limit. A new carport can start with weather alone while the roof learns from older data. |
| **Scale the example model** | Scales the output of a pre-trained 8,960 W setup. Handy for a first look. Its shading and orientation may differ from yours. |
| **Load my own model** | Uses an XGBoost model you [train elsewhere](../tools/README.md) with 15-minute readings. |

Updating keeps your existing model. You can select a power sensor with any model. The two XGBoost options use it only to compare predictions with actual production.

## Set up local learning

Open **Configure → Site and model → Learn from my PV system**. For additional arrays, open the menu next to each array.

1. Enter the bearing clockwise from north and tilt from horizontal. Flat panels have 0° tilt. The model keeps your angles as entered.
2. Enter **Total panel capacity** in watts. For 6 kWp with a 5 kW inverter, enter **6000** and set **Inverter output limit** to **5000**. At **0** the limit is the panel capacity.
3. Choose the inverter's **PV power sensor** in **W or kW**. Look for actual AC output. A kWh counter measures energy and an export sensor only sees what reaches the grid.

**Check sensor recording** means [Recorder](https://www.home-assistant.io/integrations/recorder/) may be off, the sensor may be excluded or its state class may differ from `measurement`. You can change the sensor or keep it. A new sensor needs time to build hourly statistics.

### Two roof faces, one inverter

For 6 kWp east and 4 kWp west, I would configure **one** array with the combined power sensor. Here is an example with two 35° roof faces.

| Input | Capacity | Bearing | Tilt |
| --- | ---: | ---: | ---: |
| Main settings · total capacity and first face angles | 10000 W | 90° | 35° |
| **Second roof face on the same inverter** | 4000 W | 270° | 35° |

The first face gets the remaining 6000 W. The model calculates sunlight for each side, combines them and applies the shared inverter limit. Clear all three fields in the second section to return to a single face. If each side has its own inverter and meter, [add a separate array](reference.md#multiple-arrays) instead.

## How it learns

1. **Start with physics.** The model uses sun position, panel angles, irradiance, temperature and wind. It combines your selected weather model with GFS Global. If you select GFS Global, the other source is ECMWF IFS 0.25°.
2. **Use existing readings.** PV Forecast matches up to 366 days of hourly power with weather forecasts made about 24 hours ahead from [Open-Meteo Previous Runs](https://open-meteo.com/en/docs/previous-runs-api). Availability varies by location, sensor and weather model.
3. **Check the corrections.** Ridge regression learns recurring errors. A nearest-neighbour model looks for earlier hours with similar sunlight and weather. Both account for the inverter limit. PV Forecast tests them alongside the physical model on later days held out of training. With too little data it sticks to physics.
4. **Update the weights.** New complete days inform future fits. Once enough forecasts can be checked against measurements, the model adjusts its mix separately for today and tomorrow. A sleeping inverter can miss readings at night. Gaps during daylight still rule out a day.

**How much do older readings count?** The default weighting has a 60-day half-life. With enough older readings, PV Forecast checks each weather source over two separate weeks. It switches to 120 days only if both weeks show a consistent improvement. The latest 28 usable days in long records stay separate for comparing methods.

**Live forecast** uses three consecutive five-minute averages from Recorder. A correction fades over 90 minutes. Stale readings, gaps and low light leave the original forecast in place.

**Cold days with little production** can trigger a temporary reduction after two days with enough predicted sunlight. Snow, shade and equipment outages can look alike. The card indicates when the adjustment is active.

## Optional InfluxDB

Recorder is usually enough. If you also store your inverter power readings in [InfluxDB](https://www.home-assistant.io/integrations/influxdb/), you can give PV Forecast its own read-only access. One connection serves all learning arrays.

1. Open **PV Forecast → Configure → InfluxDB**. Choose your version and enter the server URL, for example `https://influx.example.org:8086`. Use HTTPS whenever possible. Leave credentials out of the URL.
2. For **1.x**, enter the database, a separate read-only username and its password. For **2.x**, enter the organization, bucket and a token with read permission for that bucket only.
3. Leave **Measurement** empty if each sensor is stored under its unit (`W` or `kW`). Otherwise enter the measurement name. If it mixes units, use **Unit filter** to select the tag `unit_of_measurement` or the field `unit_of_measurement_str`.
4. Save to test read access. Select an array on the main card after the next training run. **InfluxDB · 120 h** means 120 usable hours. If you see **Currently using Recorder only**, check the measurement, sensor and units.

The query expects a numeric `value` field and the tags `domain=sensor` and `entity_id` without the `sensor.` prefix. Twelve five-minute averages can fill a missing training hour or shape the four quarter hours. Recorder takes priority for hourly readings and supplies live corrections, chart history and daily comparisons.

**Updating from 0.9.1?** Recorder continues to work. Set up InfluxDB once here to keep using five-minute readings. PV Forecast stores the connection in its own entry. It never imports credentials from another integration. Re-enter the password or token when editing the connection. Choose **Recorder only** to remove it.

## Check the result

**History** compares up to 60 completed days. Choose **Same day** or **Day before**. Each uses the first complete forecast saved for that day and lead time. Live corrections leave it intact. Older weather forecasts help train the model, but cannot recreate PV forecasts you never issued.

For example, the array produced **20 kWh**. The forecast was **18 kWh** and the day before produced **15 kWh**.

| Estimate | Difference | Error vs. actual |
| --- | ---: | ---: |
| Forecast | −2 kWh | −10% |
| Using the previous day's yield | −5 kWh | −25% |

The second row appears when the previous day's reading is available. At 0 kWh the percentage is undefined. The mean absolute error counts a difference of −2 kWh as 2 kWh.

Correcting an angle or inverter limit preserves comparisons for the same meter. If you change a registered meter's entity ID while PV Forecast is running, it follows the rename. A different physical meter has a separate history.

## Switch models

1. Copy `model.json` and `features.json` from the same training run to a new folder such as `/config/pv_forecast_planner/models/roof/`. Keeping the folder outside the integration protects it during updates.
2. Open **Configure → Site and model → Load my own model**. Enter the absolute path and match the training location, time zone and angles.
3. Under **Forecast and refresh**, select the secondary weather model used in training. Refresh the forecast.

The integration checks both files locally. New exports include a checksum to catch mismatched files. Home Assistant evaluates single-output numerical XGBoost trees with `reg:squarederror` at 32-bit precision. You only need XGBoost on the training computer.

## Weather files

These formats apply to the bundled and imported XGBoost models.

| Feature | Schema 1, including the example | Schema 2 |
| --- | --- | --- |
| `feature_schema_version` | Missing or 1 | 2 |
| Panel angles | Local solar model | Also passed to [Open-Meteo](https://open-meteo.com/en/docs) with converted bearing |
| Irradiance and sunshine | Original timestamp | Interval ending at 10:15 belongs to the slot starting at 10:00 |
| Missing optional values | Zero | Follow the model's trained missing-value branch |

To move to schema 2, download both weather files again, rebuild the dataset and retrain. Editing the version number alone changes the meaning of the inputs.

**Privacy** · Training runs in Home Assistant for the learning model. Open-Meteo receives the coordinates, requested weather fields, dates and model. Inverter readings stay out of the weather requests.

## Reading the curve

Each timestamp marks the start of 15 minutes of average power. At 10:07, eight minutes remain in the 10:00 interval. At 3,000 W that adds 0.4 kWh. The learning model spreads each hourly estimate across four quarter hours.

The learning model can continue with one weather source. XGBoost needs horizontal and tilted irradiance from both sources and sets power to zero when solar elevation is −5° or lower at the start of a slot. A gap in required data cuts the curve short. If the current slot is missing, the refresh fails. Energy totals for incomplete windows stay unknown. See [sensors and time windows](reference.md#sensors-and-time-windows) for caching and daylight saving time.
