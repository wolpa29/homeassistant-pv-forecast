# <img src="brand/icon.png" width="38" alt=""> PV Forecast

Home Assistant 2026.12+ · [Deutsch](docs/README.de.md) · [Sensors & examples](docs/reference.md)

When I put panels on the carport, I wanted to see how much the roof and the carport would each produce. PV Forecast shows both arrays and the total. It can also learn from your inverter readings.

<p align="center">
  <img src="assets/card.png" width="430" alt="PV Forecast with Total, Roof and Carport views">
  <br><sub>Switch arrays or drag along the curve to inspect a quarter hour.</sub>
</p>

## 1. Install

<!-- ha-marketplace:exclude-start -->
[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=wolpa29&repository=homeassistant-pv-forecast&category=integration)
[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=wolpa29&repository=homeassistant-pv-forecast&category=integration)
<!-- ha-marketplace:exclude-end -->

Choose one method and use it for updates too.

- **HACS** · Search for **PV Forecast** and select **Download**.
- **Marketplace** · Open **PV Forecast** and select **Install**. Connect GitHub if prompted.

**Restart Home Assistant.** For a new installation, go to **Settings → Devices & services → Add integration → PV Forecast** if setup doesn't open automatically.

**Updating?** Keep your existing entry. If you used InfluxDB before 0.9.2, [reconnect it once](docs/model.md#optional-influxdb). Recorder keeps working. Coming from the old planner or using the second forecast? [Check the upgrade notes first](docs/reference.md#updating).

## 2. Set up your arrays

Check the location and time zone. Give the first array a name and enter its bearing, tilt from horizontal and total panel capacity in watts.

| Example | Capacity | Bearing | Tilt |
| --- | ---: | --- | ---: |
| Roof | 6,000 W | 180° south | 35° |
| Carport | 3,000 W | 90° east | 10° |

I'd start with **Learn from my PV system**. It works from day one with weather and panel angles. You can also **Scale the example model** or [load your own XGBoost model](docs/model.md#switch-models).

- **Separate inverters** · Use **PV Forecast → Add PV array** for the carport. Give each array its own power sensor.
- **Two roof faces on one inverter** · Set up one array. For 6 kWp east and 4 kWp west, enter the east angles first and **10000 W** total. Open **Second roof face on the same inverter**, enter **4000 W** and the west angles. Choose your combined sensor once.

Under **Configure → Forecast and refresh**, choose **1–7 calendar days** including today. I use **2 days** and refresh the weather every **3 hours**.

## 3. Let Home Assistant learn

Open **Configure → Site and model** and select the inverter's measured AC power in **W or kW**. The model learns from completed days using Recorder's hourly statistics.

If **Check sensor recording** appears, check that Recorder includes the sensor and its state class is `measurement`. You can keep that sensor or leave the field blank for a forecast without measurements.

**Optional · Five-minute readings from InfluxDB**

- **InfluxDB 2.x** · Keep your existing user. Under **Load Data → API Tokens**, create a token for PV Forecast. Select **Read** only for the bucket with your PV readings.
- **InfluxDB 1.x** · Create a user with read-only access to the database containing your PV readings.

Open **PV Forecast → Configure → InfluxDB**, choose your version and enter the server URL. For 2.x, add the organization, bucket and token. [Setup guide](docs/model.md#optional-influxdb)

## 4. Add a dashboard card

Reload the page and open **Edit dashboard → Add card → By card**. Search for **PV Forecast**, pick a card and save it.

| Card | What I use it for |
| --- | --- |
| **PV Forecast** | Today's energy, switching arrays and [checking past forecasts](assets/history.png) |
| **PV Forecast · Chart** | One large chart for the total, then a compact chart for each array |
| **PV Forecast · Values** | Current readings in one row on my phone |

<p align="center">
  <img src="docs/images/compact.png" width="430" alt="PV output, forecast, battery and grid import in one row">
  <br><sub>Large chart with battery and grid import · Compact chart · Values only</sub>
</p>

For each chart, choose **Total** or one **PV array**. **History** and **Forecast** each default to 24 hours. Choose up to 168 hours or set one side to 0 to hide it. The curve ends when forecast data runs out.

- **Yellow** shows actual PV power. **Blue** shows the live forecast. Recent readings can adjust the next 90 minutes.
- **Green** shows battery charge in %. Select [Battery SoC Forecast](https://github.com/wolpa29/homeassistant-battery-forecast) under **Battery** for both readings and forecasts, or add it under **Battery forecast** alongside a separate charge sensor.
- **Pink** shows grid import. Choose a W or kW sensor that reads zero during export.

On the main card, **History** compares the first saved forecast with actual production. A forecast of 18 kWh against 20 kWh measured gives **−2 kWh (−10%)**. You can also see how close a forecast based on the previous day's yield would have been.

For Battery SoC Forecast, use the site's **Power** sensor. On the [Energy dashboard](docs/reference.md#energy-dashboard), select PV Forecast once for the site and keep your measured solar production meter.

Training runs in Home Assistant. [Open-Meteo](https://open-meteo.com/) receives the site coordinates for weather requests. Some imported models also send the panel angles.

[Manual installation](docs/reference.md#manual-installation) · [Card YAML](docs/reference.md#dashboards) · [How learning works](docs/model.md) · [Train XGBoost](tools/README.md)

## License and contributions

Copyright © 2026 Paul Wolfmajer. Released under the [GNU General Public License, version 3 only](LICENSE), without warranty. [Earlier MIT releases and credits](custom_components/pv_forecast_planner/NOTICE.txt).

If you improve the integration, I'd love to see your changes in a public fork or a pull request so others can benefit. Contributing here is voluntary.
