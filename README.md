# PV Forecast Planner

Home Assistant 2026.12+ · [Deutsch](docs/README.de.md) · [Sensors & examples](docs/reference.md)

How much solar energy is left today, and when will the panels peak? I wanted both answers on one card. The forecast runs in Home Assistant using weather data from [Open-Meteo](https://open-meteo.com/).

> [!WARNING]
> **Upgrading from 0.2.x?** Load planning is gone. Check running appliances and arrange any pending shutoffs **before updating**. [Remove the old automation steps first.](docs/reference.md#upgrading-from-02x)

<p align="center">
  <img src="assets/card.png" width="430" alt="Example solar forecast with 45 kWh left today, a peak of 7.62 kW at 12:45 and a lower dashed estimate">
  <br><sub>Example day · 45 kWh left today. The dashed line shows a more cautious estimate.</sub>
</p>

## 1. Install

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=wolpa29&repository=homeassistant-pv-forecast-planner&category=integration)

Select **Install** and connect GitHub if prompted. You can also paste [this repository URL](https://github.com/wolpa29/homeassistant-pv-forecast-planner) into **Settings → Marketplace → Add from link**. Choose **Integration** if asked.

Restart Home Assistant. If setup doesn't open, go to **Settings → Devices & services → Add integration → PV Forecast Planner**.

## 2. Set up your roof

I'd start with **Scale the example model**. You can try it without collecting any production data.

| Setup screen | What to enter |
| --- | --- |
| Your solar installation | Check the map and time zone. Bearing is 90° east, 180° south or 270° west. A flat panel has 0° tilt. |
| Configure model | Enter peak power in watts. For an 8 kWp system, enter **8000**. |
| Forecast and refresh | Start with **2 days**, a **0.90** factor and a **3 h** refresh. Two days cover today and tomorrow. |

At 0.90, a 4 kW forecast gives a conservative estimate of 3.6 kW. Actual output can be lower. The example model was trained on a different roof, so compare a few days with your meter.

Open-Meteo receives your location for weather requests. [Newer models](docs/model.md) also send panel angles.

## 3. Add the card

Reload the page. Open **Edit dashboard → Add card → PV Forecast Planner**. Choose **Forecast power** for the solid line and **Safe forecast power** for the dashed line. Drag across the chart to see each quarter hour.

For the **Energy dashboard**, edit your solar production source, keep your measured energy meter and select **PV Forecast Planner** as the forecast provider.

[Manual installation](docs/reference.md#manual-installation) · [Card YAML](docs/reference.md#dashboards) · [Train your own model](tools/README.md) · [Battery forecast](https://github.com/wolpa29/homeassistant-battery-forecast)
