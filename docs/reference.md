# PV Forecast reference

[Back to setup](../README.md)

## Manual installation

1. Back up Home Assistant and any files you added to the integration directory. Read the upgrade notes before replacing an older version.
2. Download [pv_forecast_planner-0.4.0.zip](https://github.com/wolpa29/homeassistant-pv-forecast/releases/download/v0.4.0/pv_forecast_planner-0.4.0.zip). Extract it into a temporary directory.
3. Copy the complete `custom_components/pv_forecast_planner` folder to `/config/custom_components/pv_forecast_planner`. Replace the previous integration folder as a whole so removed files do not linger.
4. Restart Home Assistant. For a first installation, follow [the setup steps](../README.md). For an upgrade, keep the existing entry.

The Marketplace manages updates for repositories installed through it. If you copy files manually, repeat these steps with the newer release when you update.

## Multiple arrays

One Home Assistant entry represents one site. Its first array is configured under **Configure → Site and model**. Use **Add PV array** for each additional array. Use the menu next to a secondary array to change or remove it. To change weather settings for all arrays, open **Configure → Forecast and refresh**.

- Each array has a name, bearing, tilt and its own scaled example or custom model. Use separate model directories for different training runs. A model trained on the whole site already includes every array in the training data. Adding the carport to that model again would count it twice.
- The arrays share coordinates, time zone, weather model, forecast length, refresh schedule and conservative factor. Identical weather requests are reused within a refresh.
- The original nine sensors represent the total. With two or more arrays you also get nine sensors per array. The card switches between the total and the individual arrays. Removing the last additional array leaves only the original nine site sensors.
- Power is summed for matching 15-minute slots. The peak is the highest **simultaneous** total. Energy totals only cover complete windows. A valid cached source marks the total as cached. When one source expires, the total becomes unavailable while healthy arrays remain usable.

### Updating from PV Forecast Planner 0.3.x

Keep the existing entry and dashboard YAML. The domain `pv_forecast_planner`, action names, card type and entity registry IDs are unchanged. Existing sensor IDs such as `sensor.pv_forecast_planner_safe_forecast_power` keep working. Update and restart, then reload the browser. The previous array becomes **PV 1**. Give it a name and confirm its size before adding the next one.

## Dashboards

Open **Edit dashboard → Add card → PV Forecast** after a full page refresh. The card is registered automatically. Choose the PV sensor and optionally the conservative sensor. Drag across the curve or use the arrow keys to inspect points. Select the title to open sensor details. If you use YAML, replace the example entity IDs with your own.

```yaml
type: custom:pv-forecast-planner-card
entity: sensor.pv_forecast_power
safe_entity: sensor.pv_forecast_conservative_power
```

For the **Energy dashboard**, edit a solar production source and select this integration as the solar forecast provider. Keep your measured production meter as the energy source. The provider returns Wh at the beginning of each 15-minute period. The current forecast is also compatible with [Battery SoC Forecast](https://github.com/wolpa29/homeassistant-battery-forecast).

## Upgrading from 0.2.x

Back up Home Assistant first. **Before upgrading, check any running appliances and disable automations that call `update_load_plan` or `run_due_load_events`.** This version removes both actions and the old schedule sensor. It sends no device commands, including pending stops. Your old YAML file is left untouched.

The integration domain, both PV sensor registry IDs and `pv_forecast_planner.update_forecast` are unchanged. Existing entries keep their site, model, options and manual update schedule. The old cache had ambiguous local timestamps. A fresh forecast replaces it on first startup. Back up your model before updating. Keep custom models [outside the integration folder](model.md) to avoid overwriting them.

To change the schedule, use **Configure → Forecast and refresh**. Set the interval to 0 for manual updates. When no valid cache is available at startup, the integration requests a forecast even in manual mode.

## Sensors and time windows

| Sensors | Meaning |
| --- | --- |
| Power and conservative power | Watts predicted for the current quarter hour. The conservative forecast multiplies the prediction by the configured factor. |
| Remaining today and tomorrow | kWh from now to local midnight and during the complete next local date. A day can have 23 or 25 hours. |
| Next 24 hours | kWh over exactly 24 hours from the latest local calculation. |
| Remaining peak power today and peak time | Highest expected W in the remaining intervals today and the beginning of that slot. No positive peak gives an unknown time. |
| Forecast status and last forecast | Source state and timestamp of the most recent successful forecast. |

The two power sensors expose `forecast` pairs of ISO UTC interval start and W for the entire stored curve. The interval beginning at 10:00 covers 10:00 up to 10:15. Only the unused fraction contributes to remaining energy. Both curves stay available live and are excluded from Recorder. Values update locally every minute. A missing interval ends coverage. An incomplete energy window stays unknown.

The attributes `today_remaining_kwh`, `tomorrow_kwh` and `next_24h_kwh` match the named periods. `total_energy_kwh` covers all remaining forecast intervals. `valid_until` is the exclusive end of the last available interval. `expires_at` limits how long the stored forecast can be used, up to 26 hours after `generated_at`.

`fresh` and `partial` describe the result of a weather request. A valid restored forecast or a failed refresh with usable data gives `cached`. Missing, expired or failed forecasts without valid data make the power and energy sensors unavailable. With scheduled updates enabled, an unsuccessful request is retried after 15 minutes.

## Actions

- `pv_forecast_planner.update_forecast` waits for the weather and calculation. Simultaneous calls share the in-progress request. A failed manual refresh raises an action error.
- `pv_forecast_planner.get_forecast` reads both live curves without a weather request. The response includes `forecast`, `safe_forecast`, `status`, `generated_at`, `interval_minutes`, `valid_until` and `expires_at`.

Both actions default to the whole site. Refreshing updates all arrays. To read just one array, select any of its PV sensors in the optional **Array sensor** field of `get_forecast`. You can also pass its entity ID, for example `data: {entity_id: sensor.carport_power}`.

Read the combined forecast in an automation with this action.

```yaml
actions:
  - action: pv_forecast_planner.get_forecast
    response_variable: solar
```

## Model and development

See [model selection and timing](model.md) and [training with CSV or SunnyPortal measurements](../tools/README.md). Train on a separate machine. Keep custom model files outside the integration folder so an update preserves them.

Run the offline checks in a Python 3.14 virtual environment from the repository root.

```bash
python -m pip install -r requirements-test.txt
python -m pytest -q
ruff check custom_components tests tools
node --check custom_components/pv_forecast_planner/www/card.js
```
