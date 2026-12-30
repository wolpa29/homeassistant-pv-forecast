# Train a forecast for your roof

To train your own **XGBoost** model, you'll need 15-minute PV readings and a separate computer.

I would start with [Learn from my PV system](../docs/model.md#set-up-local-learning) and [optional InfluxDB readings](../docs/model.md#optional-influxdb). That runs inside Home Assistant. The steps below are only for a separate XGBoost model.

## 1. Set up your site

Use Python 3.11+ and the full repository. Start in its root folder.

```bash
cd tools
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

Stay in `tools/` and edit your local copy of [the settings](.env.example) in `.env`.

| Setting | What to enter |
| --- | --- |
| `LATITUDE`, `LONGITUDE`, `TIMEZONE` | Your site and local time zone, e.g. `Europe/Vienna` |
| `PV_PANEL_AZIMUTH_DEG`, `PV_PANEL_TILT_DEG` | South-facing roof with 35° tilt → `180` and `35` |
| `START_DATE`, `END_DATE`, `ML_START_DATE`, `ML_END_DATE` | Match both ranges to your readings, inclusive (`YYYY-MM-DD`) |
| `WEATHER_SECONDARY_FORECAST_MODEL` | An Open-Meteo model covering your site |
| `PV_OBSERVED_PEAK_W` | Known peak in watts, or leave blank to use the training maximum |

Open-Meteo receives your coordinates and panel angles. Keep `.env`, measurements, logs and model files private.

## 2. Add your readings

Save your data as `data/pv_measurements/pv_measurements.csv`. Use **average AC power in watts** and include UTC offsets for clock changes.

```csv
timestamp,pv_power_w
2026-05-01T10:00:00+02:00,4321
2026-05-01T10:15:00+02:00,4780
```

The first row means 4,321 W from 10:00 to 10:15. This command adds weather data without overwriting your CSV.

```bash
python update_data.py --skip-pv --skip-measurements
```

<details>
<summary>Alternative · Create the CSV from SunnyPortal</summary>

Both options overwrite the measurements CSV. Back it up first.

**Existing exports** · Put semicolon-separated `Energy_Balance_YYYY_MM_DD.csv` files in `data/sunnyportal_raw/` and run `python update_data.py --skip-pv`.

**Download** · Only export data with permission. Set `SUNNYPORTAL_EMAIL` and `SUNNYPORTAL_PASSWORD` in your private `.env`.

```bash
playwright install chromium
python update_data.py
```

Compare a day with the portal before training.

- Use W or kW. A missing unit defaults to W.
- For interval-end timestamps, set `SUNNYPORTAL_TIMESTAMP=end`.
- For thousands separators, set `SUNNYPORTAL_NUMBER_FORMAT=en` or `de`.

After changing these settings, run `python update_data.py --skip-pv --skip-weather`.

</details>

## 3. Train and check

```bash
python train.py --skip-dataset
```

The chronological split is 70% training, 15% validation and 15% testing. In `models/pv_forecast_xgboost/metrics.json`, check the daylight test count and average error (`mae_w`). Ignore scores with zero samples.

## 4. Use it in Home Assistant

1. Copy **model.json** and **features.json** together from `models/pv_forecast_xgboost/` to a new folder such as `/config/pv_forecast_planner/models/roof/`.
2. Open **PV Forecast → Configure → Site and model → Load my own model**. Enter the folder path and match your site, time zone and panel angles.
3. Under **Forecast and refresh**, select the same secondary weather model.

Add a PV power sensor to compare forecasts under **History → Day before**. The sensor supplies measurements for that comparison. To update the XGBoost model, train it again and install the new pair of files. See [weather files and timing](../docs/model.md#weather-files).
