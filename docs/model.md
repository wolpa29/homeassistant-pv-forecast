# Which model should I use?

[Back to setup](../README.md) · [Deutsch](model.de.md)

Start with **Scale the example model**. It uses 8,960 W as a reference and scales the forecast to your system size. Shadows, multiple roof faces and inverter limits can all change the result. The conservative estimate is a multiplier, so it can still be too high.

If you have your own 15-minute production data, [train a model](../tools/README.md) on another computer. Save each forecast before the day starts. Compare it with the actual readings on sunny and cloudy days, especially at sunrise and sunset.

## Switch models

1. Copy `model.json` and `features.json` from the same training run to a new folder such as `/config/pv_forecast_planner/models/roof/`. Keep the old folder for a quick switch back.
2. Open **Configure → Site and model → Load my own model**. Use that folder's absolute path and match the training location, time zone and angles. Bearings run clockwise from north. At 350°, the panels point nearly north.
3. Under **Forecast and refresh**, select the secondary weather model used in training. Refresh the forecast. Changed settings or files invalidate the old cache.

The integration checks both files locally. New exports include a checksum to catch mismatched files. Home Assistant uses a Python reader for single-output numerical XGBoost trees with `reg:squarederror`. It evaluates the model at 32-bit precision without installing XGBoost.

## Weather files

| Feature | Schema 1, including the example | Schema 2 |
| --- | --- | --- |
| `feature_schema_version` | Missing or 1 | 2 |
| Panel angles | Local solar model | Also passed to [Open-Meteo](https://open-meteo.com/en/docs) with converted bearing |
| Irradiance and sunshine | Original timestamp | Interval ending at 10:15 belongs to the slot starting at 10:00 |
| Missing optional values | Zero | Follow the model's trained missing-value branch |

To move to schema 2, download both weather files again, rebuild the dataset and retrain. Editing the version number alone changes the meaning of the inputs.

## Reading the curve

Each timestamp marks the start of 15 minutes of average power. At 10:07, eight minutes remain in the 10:00 interval. At 3,000 W that adds 0.4 kWh. At a solar elevation of −5° or lower at the start of a slot, forecast power is zero.

Both weather models need horizontal and tilted irradiance data. A gap cuts the curve short. If the current slot is missing the refresh fails. Energy totals for incomplete windows stay unknown. See [sensors and time windows](reference.md#sensors-and-time-windows) for how the integration handles the cache and daylight saving time.
