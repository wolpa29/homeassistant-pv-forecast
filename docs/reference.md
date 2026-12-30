# PV Forecast reference

[Back to setup](../README.md) · [Model guide](model.md) · [Deutsch](README.de.md)

## Manual installation

1. Back up Home Assistant and any files you added to the integration directory. Read the [upgrade notes](#updating) before replacing an older version.
2. Download [pv_forecast_planner-0.9.2.zip](https://github.com/wolpa29/homeassistant-pv-forecast/releases/download/v0.9.2/pv_forecast_planner-0.9.2.zip). Extract it into a temporary directory.
3. Copy the complete `custom_components/pv_forecast_planner` folder to `/config/custom_components/pv_forecast_planner`. Replace the previous integration folder as a whole so removed files do not linger.
4. Restart Home Assistant. For a first installation, follow the [setup steps](../README.md). For an upgrade, keep the existing entry.

Use the same manager (Marketplace or HACS) for updates as you used for installation. If you copy files manually, repeat these steps with the newer release when you update.

## Updating

Keep your existing entry, arrays and model folders. The domain `pv_forecast_planner`, action names, main card type and primary forecast entity IDs stay the same. Even if you still see “planner” in an ID, there is no load scheduling.

- **InfluxDB users upgrading from 0.9.1 or earlier** · PV Forecast removes the old connection reference and uses Recorder. To resume five-minute history, [configure your own read-only access](model.md#optional-influxdb) once. Your existing InfluxDB integration, stored measurements and saved forecasts are unaffected.
- **Before updating from 0.4.0 or earlier** · The second, conservative forecast has been removed. Switch automations using the retired `safe_forecast_power` sensor to **Power** for the site or **Forecast power** for one array. Remove `safe_entity` from card YAML and keep `entity`. For `get_forecast`, read `forecast` instead of `safe_forecast`. Review any thresholds that relied on a lower estimate. Reload the dashboard after restarting.
- **Battery SoC Forecast** · Open **⋮ → Reconfigure** and use **Power** from the site total as the **PV forecast**.
- **From PV Forecast Planner** · Your original array becomes **PV 1**. Give it a name and confirm its size before adding the next one.
- **From 0.2.x** · [Check running appliances and outstanding shutoffs first](#upgrading-from-02x).

## Multiple arrays

One entry represents one site. Use **Configure → Site and model** for the first array and **Add PV array** for each additional array. Change or remove an additional array from its own menu. **Configure → Forecast and refresh** applies to all arrays.

| Your setup | What to enter |
| --- | --- |
| Roof and carport with separate meters | Two arrays, each with its own capacity, angles, model and AC power sensor in W or kW |
| East and west on a shared inverter | One learning array with [two roof faces](model.md#two-roof-faces-one-inverter), one AC limit and one combined meter |
| New array with no power sensor | Enter the angles and capacity and leave the sensor blank. The learning model starts with weather and sun position. |
| Separate XGBoost models | Use a separate model folder per array. A model trained on the whole site already includes every array in the training data. |

Use each panel and sensor only once. The arrays share coordinates, time zone, weather model, forecast length, refresh schedule and the [optional InfluxDB connection](model.md#optional-influxdb).

The site has eight sensors. With two or more arrays you also get eight per array. Power is summed for matching 15-minute slots. Peak power is the highest **simultaneous** total. A valid cached source marks the total as cached. When one source expires, the total becomes unavailable while the other arrays remain usable.

## Dashboards

Reload the page and open **Edit dashboard → Add card → By card**. Search for **PV Forecast**. The cards register automatically. Choose **Total** or one array under **PV array**. Drag across the curve or use the arrow keys to inspect points.

For YAML, replace the example entity IDs with your own. The main card uses the forecast sensor for the site or an individual array.

```yaml
type: custom:pv-forecast-planner-card
entity: sensor.pv_forecast_power
```

### Chart and Values

My dashboard has a large chart for the total, battery and grid import on the left. On the right I use a compact chart for each array.

| Card option | What to set |
| --- | --- |
| `entity` | Site **Power** or array **Forecast power** sensor |
| `name` | Optional heading |
| `layout` | `large` or `compact` for a chart, `values` for numbers only. Chart defaults to `large`. **PV Forecast · Values** (`custom:pv-forecast-values`) defaults to `values`. |
| `past_hours` and `future_hours` | **History** and **Forecast** each default to 24. Choose whole hours from 0 to 168. Use 0 to hide one side. Keep at least one side above 0. |
| `battery_entity` | Optional charge level sensor in %. The main **Battery SoC Forecast** sensor also supplies its own forecast. |
| `battery_forecast_entity` | Optional **Battery SoC Forecast** sensor if you use a separate sensor for the measured charge level |
| `grid_entity` | Optional **Grid import** power sensor in W or kW. Use a meter that reads zero during export. |

Tap the PV, battery or grid reading to see its sensor history. When several arrays supply the total, choose which PV meter to open. Grid import only affects the display. Keep the household load sensor in Battery SoC Forecast unchanged.

**Site total with battery and grid import**

```yaml
type: custom:pv-forecast-chart
entity: sensor.pv_forecast_power
name: Total
layout: large
battery_entity: sensor.battery_soc_forecast
grid_entity: sensor.grid_import_power
past_hours: 12
future_hours: 24
```

**Single array** · Duplicate this card and change the name and sensor for the carport.

```yaml
type: custom:pv-forecast-chart
entity: sensor.roof_power
name: Roof
layout: compact
```

**How far ahead?** Under **Configure → Forecast and refresh**, choose 1–7 calendar days including today. At noon a two-day forecast usually extends another 36 hours, through tomorrow night. A card set to 48 hours can only show the available forecast. Missing weather data can shorten it further.

**Actual** is the live inverter reading. The total needs readings from every array. **Live forecast** is the predicted average for the current quarter hour. Recent measurements can adjust the next 90 minutes. For past intervals the chart combines three five-minute Recorder averages and keeps up to seven days of live forecasts since setup. Gaps stay empty.

### Energy dashboard

Edit a solar production source and select PV Forecast once for the site. Keep your measured production meter as the energy source. The integration supplies Wh at the beginning of each 15-minute period. After a weather refresh it includes earlier forecast intervals saved today when all arrays have a value. Your measured energy stays separate.

### Forecast history

Connect a measured power sensor and select **History** on the main card. Choose a completed day. The chart shows hourly power in kW and the values below it show daily energy in kWh.

| Selection | Forecast saved locally |
| --- | --- |
| **Same day** | First complete forecast that day, before daylight starts |
| **Day before** | First complete forecast from the previous day. Set the forecast length to at least two days. |

These forecasts stay fixed after later corrections. **Error vs. actual** is the difference divided by measured energy. **Using the previous day’s yield** shows the error if you had simply predicted yesterday's production. The [worked example](model.md#check-the-result) explains both. The mean absolute error covers comparable days in the last 60 days for the selected lead time.

The site total needs readings and matching forecasts for all arrays. A change to panel angles keeps past comparisons for the same meter. If you rename a registered power sensor while PV Forecast is running, the integration follows its new entity ID. A different meter starts a separate history.

**No comparisons yet?** Check that Recorder stores hourly means. A new sensor needs time. Wait for a full day with a saved forecast and readings throughout daylight. Inverters may stop reporting overnight. The [weather archive](model.md#how-it-learns) cannot supply missing PV forecasts. Viewing comparisons requires read access to the forecast and production sensors.

## Upgrading from 0.2.x

Back up Home Assistant first. **Before upgrading, check any running appliances and disable automations that call `update_load_plan` or `run_due_load_events`.** The integration no longer sends device commands, including pending stops. Both actions and the old schedule sensor are removed. Your old YAML file is left untouched.

Keep the existing entry and follow the [upgrade notes](#updating). The manual update schedule stays in place. A fresh forecast replaces the old cache on first startup. Keep custom models [outside the integration folder](model.md#switch-models) so updates preserve them.

## Sensors and time windows

| Sensors | Meaning |
| --- | --- |
| Power on the site, Forecast power on an array | Watts predicted for the current quarter hour |
| Remaining today and tomorrow | kWh from now to local midnight and during the complete next local date. A day can have 23 or 25 hours. |
| Next 24 hours | kWh over exactly 24 hours from the latest local calculation |
| Remaining peak power today and peak time | Highest expected W in today's remaining intervals and the beginning of that slot. No positive peak gives an unknown time. |
| Forecast status and last forecast | Source state and timestamp of the most recent successful forecast |

The power sensor exposes the curve in its `forecast` attribute. Each pair contains the ISO UTC interval start and power in W. A point at 10:00 covers 10:00 up to 10:15. Only the unused fraction contributes to remaining energy. The curve is available live and excluded from Recorder. Values update locally every minute. A missing interval ends coverage. An incomplete energy window stays unknown.

The attributes `today_remaining_kwh`, `tomorrow_kwh` and `next_24h_kwh` match the named periods. `total_energy_kwh` covers all remaining forecast intervals. `valid_until` is the exclusive end of the last available interval. `expires_at` limits the stored forecast to at most 26 hours after `generated_at`.

`fresh` and `partial` describe the result of a weather request. A valid restored forecast or a failed refresh with usable data gives `cached`. Without usable data, power and energy sensors become unavailable. Scheduled updates retry failed requests after 15 minutes. A refresh interval of 0 enables manual updates. If startup finds no valid cache, the integration requests a forecast once.

## Actions

- `pv_forecast_planner.update_forecast` refreshes all arrays and waits for the calculation. Simultaneous calls share the in-progress request. A failed manual refresh raises an action error.
- `pv_forecast_planner.get_forecast` reads the current curve without a weather request. The response includes `forecast`, `status`, `generated_at`, `interval_minutes`, `valid_until` and `expires_at`.

To read just one array, select any of its PV sensors in the optional **Array sensor** field of `get_forecast`. You can also pass its entity ID, for example `data: {entity_id: sensor.carport_power}`.

Read the combined forecast in an automation with this action.

```yaml
actions:
  - action: pv_forecast_planner.get_forecast
    response_variable: solar
```

## Model and development

See [model selection and timing](model.md). The adaptive model trains inside Home Assistant. For custom XGBoost models, [train with CSV or SunnyPortal measurements](../tools/README.md) on a separate machine.

Run the [integration checks](../.github/workflows/checks.yml) from the repository root with a Python 3.14 virtual environment and Node.js installed.

```bash
python -m pip install -r requirements-test.txt
python -m pip install playwright==1.66.1
python -m playwright install chromium
ruff check custom_components tests tools
python -m pytest -q -rs
node --check custom_components/pv_forecast_planner/www/card.js
```

The [main card](../tests/test_card_history.py) and [chart](../tests/test_card_segments.py) checks need Playwright and Chromium. GitHub Actions installs both and runs Hassfest and HACS validation. On tagged builds it checks that the tag matches the manifest version.
