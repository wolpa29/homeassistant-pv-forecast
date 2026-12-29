# PV Forecast

Home Assistant 2026.12+ · [Deutsch](docs/README.de.md) · [Sensors & examples](docs/reference.md)

I have panels on the roof and on the carport. I wanted to see how much each one will produce and how much I'll have in total.

<p align="center">
  <img src="assets/card.png" width="430" alt="Solar forecast with Total, Roof and Carport views and a dashed conservative estimate">
  <br><sub>Example day · Switch between Total, Roof and Carport, or drag across the chart to see a quarter hour.</sub>
</p>

**Already using PV Forecast Planner?** Update the existing integration. Your current sensors become the site total. If you're still on 0.2.x, [check pending shutoffs before updating](docs/reference.md#upgrading-from-02x).

## 1. Install

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=wolpa29&repository=homeassistant-pv-forecast&category=integration)

Select **Install** and connect GitHub if prompted. You can also paste [this repository URL](https://github.com/wolpa29/homeassistant-pv-forecast) into **Settings → Marketplace → Add from link**. Choose **Integration** if asked.

Restart Home Assistant. If setup doesn't open, go to **Settings → Devices & services → Add integration → PV Forecast**.

## 2. Set up your first array

Check your location and time zone. Name the first array **Roof** and choose **Scale the example model**. Enter the peak power of that array alone. For 6 kWp, enter **6000**.

Start with **2 days** and a **3 h** weather refresh. At a factor of **0.90**, a 4 kW forecast gives a dashed estimate of 3.6 kW. Actual output can be lower.

## 3. Add a carport or another roof

Under **Devices & services → PV Forecast**, choose **Add PV array**. Each array has its own model, orientation and size. Here's an example for one site.

| Array | Peak power | Compass bearing | Tilt |
| --- | ---: | --- | ---: |
| Roof | 6,000 W | 180° south | 35° |
| Carport | 3,000 W | 90° east | 10° |

Count each panel once. If your old model already covers both arrays, [check it before splitting them](docs/reference.md#multiple-arrays). To rename the first array, use **Configure → Site and model**.

## 4. Add the card

Reload the page. Select **Edit dashboard → Add card → PV Forecast**. Pick **Power** for the solid line and **Conservative power** for the dashed one. The array switcher appears when you have more than one array.

For [Battery SoC Forecast](https://github.com/wolpa29/homeassistant-battery-forecast), choose a **site total** power sensor. On the Energy dashboard, use PV Forecast once for the whole site and keep your measured solar production meter.

The forecast runs locally. [Open-Meteo](https://open-meteo.com/) receives your coordinates for weather requests and, with newer models, the panel angles.

[Manual installation](docs/reference.md#manual-installation) · [Card YAML](docs/reference.md#dashboards) · [Train your own model](tools/README.md)
