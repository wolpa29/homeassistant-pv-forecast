# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Optional Chromium checks for the compact Lovelace cards, using simulated HA data."""

import os
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
CARD = (
    Path(__file__).resolve().parents[1]
    / "custom_components/pv_forecast_planner/www/card.js"
)


@pytest.fixture
def page():
    with playwright.sync_playwright() as pw:
        executable = (
            os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or pw.chromium.executable_path
        )
        if not Path(executable).is_file():
            pytest.skip("install Chromium with playwright install chromium")
        browser = pw.chromium.launch(executable_path=executable, headless=True)
        try:
            view = browser.new_page(viewport={"width": 280, "height": 720})
            view.set_default_timeout(3000)
            errors = []
            view.on("pageerror", lambda e: errors.append(str(e)))
            view.set_content("""<html lang="de"><style>body{margin:0}</style>
                <pv-forecast-chart></pv-forecast-chart><pv-forecast-values></pv-forecast-values></html>""")
            view.add_script_tag(path=str(CARD))
            view.evaluate("""() => {
              const slot = Date.parse("2026-04-15T12:15:00Z");
              window.now = slot + 6*60000;
              Date.now = () => now;
              const iso = i => new Date(slot+i*900000).toISOString();
              const attrs = {pv_site_id:"demo", pv_array_id:"total",
                production_entities:["sensor.a","sensor.b"],
                forecast_format:["datetime","pv_power_w"],
                forecast:[[iso(-1),9999],[iso(0),3000],[iso(1),2000],[iso(2),0]]
              };
              const state = (name, state, attributes) => ({entity_id:"sensor."+name, state, attributes});
              window.states = {
                "sensor.a":state("a","1250",{unit_of_measurement:"W"}),
                "sensor.b":state("b",".75",{unit_of_measurement:"kW"}),
                "sensor.roof":state("roof","500",{...attrs,pv_array_id:"primary",
                  production_entities:["sensor.a"],forecast:[[iso(0),500]]}),
                "sensor.all":state("all","3000",attrs),
              };
              window.calls = [];
              window.waiting = {};
              const callWS = request => new Promise((resolve,reject) => {
                calls.push(request);
                waiting[request.entity_id] = {reject,finish:()=>resolve({points:[
                  [iso(-4),0,0],[iso(-3),500,700],[iso(-2),null,null],
                  [iso(-1),1000,1300],[iso(0),9999,9999]
                ]})};
              });
              window.hass={states,callWS,locale:{language:"de"},config:{time_zone:"Europe/Vienna"}};
              window.chart=document.querySelector("pv-forecast-chart");
              window.values=document.querySelector("pv-forecast-values");
              for(const el of [chart,values]) el.setConfig(el.constructor.getStubConfig(hass));
              window.refresh=()=>{chart.hass=values.hass={...hass}};
              refresh();
            }""")
            yield view
            assert not errors
        finally:
            browser.close()


def test_picker_values_and_history(page):
    """Both previews work immediately. Only the chart asks for completed intervals."""
    assert page.evaluate("window.customCards.filter(c=>c.preview).map(c=>c.type)") == [
        "pv-forecast-planner-card",
        "pv-forecast-chart",
        "pv-forecast-values",
    ]
    assert page.evaluate("chart.constructor.getStubConfig(hass)") == {
        "entity": "sensor.all"
    }
    for kind in ["pv-forecast-planner-card", "pv-forecast-chart", "pv-forecast-values"]:
        assert (
            page.evaluate(
                "kind=>customElements.get(kind).getConfigElement().localName", kind
            )
            == "pv-forecast-chart-editor"
        )
    assert page.evaluate("calls") == [
        {"type": "pv_forecast_planner/overlay", "entity_id": "sensor.all"}
    ]
    page.evaluate("waiting['sensor.all'].finish()")
    chart = page.locator("pv-forecast-chart")
    values = page.locator("pv-forecast-values")
    for card in (chart, values):
        assert card.locator(".label").all_text_contents() == [
            "Ist",
            "Live-Prognose",
        ]
        assert card.locator("strong").all_text_contents() == ["2kW", "3kW"]
        assert card.evaluate("""e => {
          const metrics = [...e.shadowRoot.querySelectorAll('.metric')];
          return e.scrollWidth <= e.clientWidth &&
            new Set(metrics.map(m=>m.offsetTop)).size === 1 &&
            metrics.every(m=>m.scrollWidth <= m.clientWidth+1);
        }""")
    assert values.locator("svg").count() == 0
    plot = chart.locator(".plot")
    assert plot.locator(".trace").count() == 2
    assert plot.locator(".trace").last.get_attribute("d").count("M") == 2
    assert "Jetzt · 14:21" in plot.get_attribute("aria-valuetext")
    plot.press("ArrowLeft")
    assert plot.locator(".tip").inner_text().splitlines() == [
        "Heute · 14:00–14:15",
        "Ist 1 kW",
        "Live-Prognose 1,3 kW",
    ]
    plot.press("ArrowLeft")
    assert plot.locator(".tip").inner_text().count("—") == 2
    plot.press("ArrowLeft")
    plot.press("ArrowLeft")
    assert "Ist 0 W" in plot.locator(".tip").inner_text()
    plot.press("Escape")
    assert not plot.locator(".tip").is_visible()
    page.evaluate("states['sensor.b'].state='unavailable'; refresh()")
    assert values.locator("strong").first.inner_text() == "—"
    assert not plot.locator(".live").is_visible()
    page.evaluate("states['sensor.b'].state='12.1'; refresh()")
    assert chart.locator("strong").first.text_content() == "13,4kW"
    assert page.evaluate("calls.length") == 1
    page.evaluate("window.now+=900000; refresh(); refresh()")
    assert chart.locator("strong").all_text_contents() == ["13,4kW", "2kW"]
    assert page.evaluate("calls.length") == 2


def test_forecast_without_overlay(page):
    """Missing access or late responses cannot mix arrays or imply zero production."""
    page.evaluate("""() => {
        chart.setConfig({entity:"sensor.roof",obsolete_option:"sensor.old"});
        hass.locale.language="en"; delete states["sensor.a"]; refresh();
        waiting["sensor.roof"].reject(new Error("not authorized"));
        waiting["sensor.all"].finish();
    }""")
    chart = page.locator("pv-forecast-chart")
    assert chart.locator(".label").all_text_contents() == ["Actual", "Live forecast"]
    assert chart.locator("strong").all_text_contents() == ["—", "500W"]
    assert chart.locator(".trace").count() == 1
    chart.locator(".plot").press("ArrowLeft")
    assert chart.locator(".tip").inner_text().count("—") == 2
    page.evaluate("refresh(); refresh()")
    assert page.evaluate("calls.length") == 2
    page.evaluate("hass.connected=false; refresh()")
    assert chart.locator("strong").all_text_contents() == ["—", "500W"]
    page.evaluate("window.now+=900000; refresh()")
    assert chart.locator("strong").all_text_contents() == ["—", "—"]


def test_overlay_retries_incomplete_last_interval_once(page):
    """Recorder can fill the last sample after the initial quarter-hour draw."""
    page.evaluate("""() => {
        calls.length = 0;
        window.slot = Date.parse("2026-04-15T12:15:00Z");
        window.readAt = offset => {window.now = slot + offset; refresh()};
        const iso = i => new Date(slot+i*900000).toISOString();
        window.tail = [null, 1300, 60, 0];
        hass.callWS = async request => {
            calls.push(request);
            return {points:[[iso(-2),500,700,60,0], [iso(-1),...tail]]};
        };
        states['sensor.bat']={entity_id:'sensor.bat',state:'60',attributes:{unit_of_measurement:'%'}};
        states['sensor.grid']={entity_id:'sensor.grid',state:'0',attributes:{unit_of_measurement:'W'}};
        readAt(100);
        chart.setConfig({entity:"sensor.all",past_hours:1,battery_entity:"sensor.bat",grid_entity:"sensor.grid"});
    }""")
    plot = page.locator("pv-forecast-chart .plot")
    plot.press("ArrowLeft")
    assert "Ist —" in plot.locator(".tip").inner_text()
    page.evaluate("tail[0]=750; readAt(59000)")
    assert page.evaluate("calls.length") == 1
    page.evaluate("readAt(60100); refresh()")
    assert page.evaluate("calls.length") == 2
    plot.press("ArrowLeft")
    assert "Ist 750 W" in plot.locator(".tip").inner_text()
    for column, requests in ((2, 2), (3, 2), (None, 1)):
        page.evaluate(
            """missing=>{
              calls.length=0; window.slot+=900000;
              tail=[0,null,0,0];
              if (missing !== null) tail[missing]=null;
              readAt(100);
            }""",
            column,
        )
        page.evaluate("readAt(60100)")
        page.evaluate("readAt(120100);readAt(300100)")
        assert page.evaluate("calls.length") == requests


def test_detail_editor_and_missing_statistics(page):
    """Peak power and meters must not be offered as PV forecast sources."""
    page.evaluate("""() => {
        states['sensor.peak_power']={entity_id:'sensor.peak_power',state:'9000',
          attributes:{unit_of_measurement:'W',device_class:'power',pv_site_id:'demo'}};
        window.full = document.createElement('pv-forecast-planner-card');
        const editor=full.constructor.getConfigElement();
        document.body.append(full,editor);
        const config={type:"custom:pv-forecast-planner-card",entity:"sensor.peak_power"};
        full.setConfig(config);
        editor.setConfig(config);
        editor.addEventListener("config-changed",e=>full.setConfig(e.detail.config));
        Object.assign(states["sensor.roof"].attributes,
          {production_statistics_missing:true,learning_mode:"adaptive"});
        full.hass = editor.hass = hass;
    }""")
    editor = page.locator("pv-forecast-chart-editor")
    full = page.locator("pv-forecast-planner-card")
    assert "Karteneditor" in full.locator(".empty").inner_text()
    assert editor.locator("[data-key]").evaluate_all(
        "els=>els.map(e=>e.dataset.key)"
    ) == ["entity", "name"]
    picker = editor.locator("select")
    assert picker.input_value() == ""
    assert picker.evaluate(
        "e=>[...e.options].filter(o=>!o.disabled).map(o=>o.value)"
    ) == [
        "sensor.all",
        "sensor.roof",
    ]
    picker.select_option("sensor.roof")
    assert "Recorder" in full.locator(".statistics").inner_text()
    assert "90 Minuten" in full.locator(".history-note").inner_text()
    assert full.get_by_role("button", name="Live-Prognose").is_visible()
    picker.select_option("sensor.all")
    assert full.locator(".statistics").count() == 0
    assert full.locator(".plot").is_visible()


def test_history_compares_daily_errors_to_previous_day(page):
    """Compare the fixed forecast with yesterday's yield across DST, gaps and zero."""
    page.evaluate("""() => {
        const full=document.createElement("pv-forecast-planner-card");
        document.body.append(full);
        full.setConfig({entity:"sensor.all"});
        states["sensor.all"].attributes.history_days=4;
        const days=[
          {date:"2026-03-26",actual_kwh:0,today_kwh:10},
          {date:"2026-03-28",actual_kwh:25,today_kwh:20},
          {date:"2026-03-29",actual_kwh:12,today_kwh:12},
          {date:"2026-03-30",actual_kwh:10,today_kwh:11.05,tomorrow_kwh:9}
        ];
        full.hass={...hass,callWS:async()=>({days})};
    }""")
    full = page.locator("pv-forecast-planner-card")
    full.get_by_role("button", name="Verlauf").click()
    assert "ohne spätere Korrekturen" in full.locator(".history-note").inner_text()
    comparison = full.locator(".comparison strong")
    assert comparison.all_text_contents() == ["+10,5 %", "+20 %"]
    full.get_by_role("button", name="Am Vortag").click()
    assert comparison.all_text_contents() == ["-10 %", "+20 %"]
    dates = full.locator(".date-nav select")
    dates.select_option("2026-03-29")
    assert not comparison.count()
    full.get_by_role("button", name="Am selben Tag").click()
    assert comparison.all_text_contents() == ["0 %", "+108,3 %"]
    dates.select_option("2026-03-28")
    assert comparison.all_text_contents() == ["-20 %"]
    dates.select_option("2026-03-26")
    assert comparison.all_text_contents() == ["—"]


def test_local_clock_and_learning_source(page):
    """Distinguish both 02:00 intervals and report an optional Recorder fallback."""
    page.evaluate("""() => {
        window.full = document.createElement('pv-forecast-planner-card');
        document.body.append(full);
        full.setConfig({entity:"sensor.all"});
        const main = states["sensor.all"];
        states["sensor.all"] = {...main,attributes:{...main.attributes,learning_influx_hours:142}};
        full.hass = hass;
    }""")
    summary = page.locator("pv-forecast-planner-card .learning")
    assert "InfluxDB · 142 h" in summary.inner_text()
    page.evaluate("""() => {
        window.now = Date.parse("2026-10-25T01:03:00Z");
        const main = states["sensor.all"];
        states["sensor.all"] = {...main,attributes:{...main.attributes,learning_influx_hours:0}};
        full.hass = hass;
        refresh();
    }""")
    assert "Zurzeit nur Recorder" in summary.inner_text()
    plot = page.locator("pv-forecast-chart .plot")
    assert "02:03 GMT+1" in plot.get_attribute("aria-valuetext")
    plot.press("ArrowLeft")
    assert "02:45 GMT+2–02:00 GMT+1" in plot.locator(".tip").inner_text()


def test_chart_layout_after_ha_card_slot_and_resize(page):
    """Home Assistant projects card content only after its first Lit update."""
    page.evaluate("""() => {
        document.body.replaceChildren();
        window.mounts = 0;
        customElements.define("ha-card", class extends HTMLElement {
            connectedCallback() {
                const shadow = this.attachShadow({mode: "open"});
                // Prevent a broken redraw loop from blocking the test itself.
                if (++window.mounts > 40) throw new Error("Repeated ha-card creation");
                queueMicrotask(() => {
                    const plot = this.querySelector(".plot");
                    if (plot && (plot.clientWidth || plot.clientHeight))
                        throw new Error("Unslotted plot already has dimensions");
                    shadow.append(document.createElement("slot"));
                });
            }
        });
        window.cards = ["pv-forecast-chart", "pv-forecast-planner-card"].map(tag => {
            const card = document.createElement(tag);
            card.setConfig({entity:"sensor.all"});
            document.body.append(card);
            card.hass = hass;
            return card;
        });
        window.axes = () => cards.map(card => {
            const plot = card.shadowRoot.querySelector(".plot");
            if (!plot) return null;
            const lines = [...plot.querySelectorAll("svg .axis")].map(path => path.getBBox());
            return {
                name: card.localName, width: plot.clientWidth, height: plot.clientHeight,
                widths: lines.map(line => line.width), y: lines.map(line => line.y)
            };
        });
        window.frames = async count => {
            for(let i=0; i<count; i++) await new Promise(requestAnimationFrame);
            return window.mounts;
        };
    }""")
    for width in (280, 640):
        page.set_viewport_size({"width": width, "height": 900})
        mounts = page.evaluate("frames(6)")
        assert page.evaluate("frames(4)") == mounts, "ha-card redraw loop"
        for plot in page.evaluate("axes()"):
            assert plot and plot["width"] > width * 0.75 and plot["height"] > 100, plot
            assert len(plot["widths"]) >= 2, plot
            assert all(
                plot["width"] * 0.7 <= axis <= plot["width"] for axis in plot["widths"]
            ), plot
            assert 0 <= min(plot["y"]) < max(plot["y"]) <= plot["height"], plot
            assert max(plot["y"]) - min(plot["y"]) > plot["height"] * 0.5, plot


def test_editor_chooses_array_layout_and_ranges(page):
    page.evaluate("""() => {
      states['sensor.roof'].attributes.pv_array_name = 'Dach & West';
      states['sensor.bat']={entity_id:'sensor.bat',state:'21',attributes:{
        friendly_name:'Speicher', unit_of_measurement:'%'}};
      window.editor = chart.constructor.getConfigElement();
      editor.setConfig({type:'custom:pv-forecast-chart',entity:'sensor.all'});
      editor.hass=hass;
      document.body.append(editor);
      editor.addEventListener('config-changed',ev=>{
        window.cfg=ev.detail.config;
        chart.setConfig(cfg);editor.setConfig({...cfg});
      });
    }""")
    editor = page.locator("pv-forecast-chart-editor")
    chart = page.locator("pv-forecast-chart")
    array = editor.locator('[data-key="entity"]')
    assert array.locator("option").all_text_contents() == ["Gesamt", "Dach & West"]
    array.select_option("sensor.roof")
    assert chart.locator("strong").all_text_contents() == ["1,25kW", "500W"]
    editor.locator('[data-key="name"]').fill("Dach <Süd>")
    editor.get_by_text("Kompakt", exact=True).click()
    assert chart.locator("h3").text_content() == "Dach <Süd>"
    assert chart.locator(".compact .plot").evaluate("e => e.offsetHeight") < 160
    editor.locator('[data-key="battery_entity"]').select_option("sensor.bat")
    past = editor.locator('[data-key="past_hours"]')
    future = editor.locator('[data-key="future_hours"]')
    past.fill("72")
    future.fill("12")
    future.press("Tab")
    assert page.evaluate("cfg.past_hours === 72 && cfg.future_hours === 12")
    assert page.evaluate("calls.at(-1)") == {
        "type": "pv_forecast_planner/overlay",
        "entity_id": "sensor.roof",
        "battery_entity": "sensor.bat",
        "past_hours": 72,
    }
    editor.get_by_text("Nur Werte", exact=True).click()
    assert past.count() == 0 and chart.locator("svg").count() == 0
    assert chart.locator("strong").all_text_contents() == ["1,25kW", "500W", "21%"]
    editor.get_by_text("Groß", exact=True).click()
    assert past.input_value() == "72"
    assert chart.locator(".large .plot").evaluate("e => e.offsetHeight") > 160
    editor.locator('[data-key="battery_entity"]').select_option("")
    assert chart.locator("strong").count() == 2


def test_separate_battery_and_unaligned_end(page):
    page.evaluate("""() => {
      const iso = m => new Date(now + m*60000).toISOString();
      states["sensor.soc"]={entity_id:"sensor.soc",state:"0",attributes:{unit_of_measurement:"%"}};
      states["sensor.battery"]={entity_id:"sensor.battery",state:"51",attributes:{
        unit_of_measurement:"%",forecast:[[iso(-1),51],[iso(9),55],[iso(13),60]]}};
      hass.callWS=async request=>({points:[
        [iso(-51),200,170,45], [iso(-36),100,150,null],
        [iso(-21),0,100,0],[iso(-6),10000,10000,100]]});
      refresh();
      chart.setConfig({entity:"sensor.all",past_hours:6,future_hours:12,
        battery_entity:"sensor.soc",battery_forecast_entity:"sensor.battery"});
      refresh();
    }""")
    card = page.locator("pv-forecast-chart")
    assert card.locator("strong").all_text_contents() == ["2kW", "3kW", "0%"]
    assert card.locator(".soc.history").get_attribute("d").count("M") == 2
    assert card.locator(".soc.estimate").get_attribute("d").count("L") == 2
    assert card.locator(".limit").inner_text().startswith("PV bis")
    plot = card.locator(".plot")
    plot.press("ArrowRight")
    assert "Batterie 55 %" in plot.locator(".tip").inner_text()
    plot.press("ArrowRight")
    assert "Batterie —" in plot.locator(".tip").inner_text()
    page.evaluate("states['sensor.soc'].state='unavailable';refresh()")
    assert card.locator("strong").last.inner_text() == "—"
    assert not card.locator("circle.charge").is_visible()
    page.evaluate("""() => {
      chart.setConfig({entity:"sensor.all",battery_entity:"sensor.battery",layout:"compact"});
      refresh();
    }""")
    assert card.locator(".soc.estimate").count() == 1
    assert card.locator("strong").last.text_content() == "51%"
    for width in (220, 280, 360, 480, 620):
        page.set_viewport_size({"width": width, "height": 630})
        assert card.evaluate("""e => {
          const metrics = [...e.shadowRoot.querySelectorAll('.metric')];
          return e.scrollWidth <= e.clientWidth &&
            new Set(metrics.map(m=>m.offsetTop)).size === 1 &&
            metrics.every(m=>m.scrollWidth <= m.clientWidth+1);
        }""")


def test_one_sided_chart_and_long_horizon(page):
    page.evaluate("""() => {
      const slot=now-now%900000;
      states['sensor.all'].attributes.forecast=Array.from({length:650},
        (_,i)=>[new Date(slot + i*900000).toISOString(), i===340?9200:100]);
      window.setRange=(past_hours,future_hours) => chart.setConfig({
        entity:'sensor.all',past_hours,future_hours});
      setRange(0,120);
    }""")
    plot = page.locator("pv-forecast-chart .plot")
    assert page.evaluate("calls.length") == 1
    assert plot.get_attribute("aria-valuemax") == "480"
    assert plot.locator(".trace").first.get_attribute("d").count("L") == 481
    assert plot.locator(".axis").count() == 5
    assert not plot.locator('[d*="NaN"]').count()
    page.evaluate("setRange(168,0)")
    assert page.evaluate("calls.at(-1).past_hours") == 168
    assert plot.get_attribute("aria-valuemax") == "672"
    assert plot.get_attribute("aria-valuenow") == "672"
    page.evaluate("setRange(12,36)")
    assert plot.get_attribute("aria-valuenow") == "48"
    assert plot.get_attribute("aria-valuemax") == "192"
    for hours in ((-1, 24), (0, 0), (24, 169), (0.5, 10)):
        with pytest.raises(playwright.Error):
            page.evaluate("h=>setRange(...h)", hours)


def test_grid_picker_and_history_without_battery(page):
    """Only import power is measured. Neither a battery nor a forecast is required."""
    page.evaluate("""() => {
      const iso = i => new Date(now - 360000 + i*900000).toISOString();
      states['sensor.all'].attributes.unit_of_measurement = 'W';
      states['sensor.grid']={entity_id:'sensor.grid',state:'1.25',attributes:{
        friendly_name:'Netzbezug',unit_of_measurement:'kW',device_class:'power'}};
      states['sensor.energy']={entity_id:'sensor.energy',state:'55',attributes:{
        friendly_name:'Netzbezug heute',unit_of_measurement:'kWh',device_class:'energy'}};
      hass.callWS=async request=>{
        calls.push(request);
        return {points:[
          [iso(-4),0,0,null,0],[iso(-3),200,400,null,100],
          [iso(-2),300,400,null,null],[iso(-1),100,150,null,480],
          [iso(0),100,150,null,9999],[iso(1),100,150,null,9999]
        ]};
      };
      refresh();
      const editor=chart.constructor.getConfigElement();
      editor.setConfig({type:'custom:pv-forecast-chart',entity:'sensor.all'});
      editor.hass=hass;
      document.body.append(editor);
      editor.addEventListener('config-changed',ev=>chart.setConfig(ev.detail.config));
      document.addEventListener('hass-more-info',ev=>window.selected=ev.detail.entityId);
    }""")
    picker = page.locator('pv-forecast-chart-editor select[data-key="grid_entity"]')
    options = picker.evaluate("e => [...e.options].map(o=>o.value)")
    assert "sensor.grid" in options
    assert "sensor.all" not in options and "sensor.energy" not in options
    picker.select_option("sensor.grid")
    assert page.evaluate("calls.at(-1)") == {
        "type": "pv_forecast_planner/overlay",
        "entity_id": "sensor.all",
        "grid_entity": "sensor.grid",
    }
    chart = page.locator("pv-forecast-chart")
    assert chart.locator(".label").all_text_contents() == [
        "Ist",
        "Live-Prognose",
        "Netzbezug",
    ]
    assert chart.locator(".metric.grid strong").text_content() == "1,25kW"
    chart.locator(".metric.grid").click()
    assert page.evaluate("window.selected") == "sensor.grid"
    plot = chart.locator(".plot")
    assert plot.locator(".grid-trace").get_attribute("d").count("M") == 2
    plot.press("ArrowLeft")
    assert "Netzbezug 480 W" in plot.locator(".tip").inner_text()
    plot.press("ArrowLeft")
    assert "Netzbezug —" in plot.locator(".tip").inner_text()
    for _ in range(3):
        plot.press("ArrowRight")
    assert all(
        line == "Netzbezug —"
        for line in plot.locator(".tip").inner_text().splitlines()
        if line.startswith("Netzbezug")
    )
    picker.select_option("")
    assert chart.locator(".metric.grid,.grid-trace").count() == 0
    assert "grid_entity" not in page.evaluate("calls.at(-1)")


def test_grid_live_readings_and_four_metric_layout(page):
    """Both optional readings fit one row and a values-only card needs no history."""
    page.evaluate("""() => {
      states['sensor.bat']={entity_id:'sensor.bat',state:'97.5',attributes:{unit_of_measurement:'%'}};
      states['sensor.grid']={entity_id:'sensor.grid',state:'1250',attributes:{unit_of_measurement:'W'}};
      const config={entity:'sensor.all',battery_entity:'sensor.bat',grid_entity:'sensor.grid'};
      calls.length=0;
      values.setConfig(config);
      chart.setConfig({...config,layout:'large'});
      refresh();
    }""")
    assert page.evaluate("calls") == [
        {
            "type": "pv_forecast_planner/overlay",
            "entity_id": "sensor.all",
            "battery_entity": "sensor.bat",
            "grid_entity": "sensor.grid",
        }
    ]
    chart = page.locator("pv-forecast-chart")
    values = page.locator("pv-forecast-values")
    for card in (chart, values):
        assert card.locator(".label").all_text_contents() == [
            "Ist",
            "Prognose",
            "Batterie",
            "Netzbezug",
        ]
        assert card.locator(".metrics strong").all_text_contents() == [
            "2kW",
            "3kW",
            "97,5%",
            "1,25kW",
        ]
    for width in (240, 280, 360, 480):
        page.set_viewport_size({"width": width, "height": 720})
        for card in (chart, values):
            assert card.evaluate("""e => {
              const metrics = [...e.shadowRoot.querySelectorAll('.metric')];
              return e.scrollWidth <= e.clientWidth &&
                new Set(metrics.map(m=>m.offsetTop)).size === 1 &&
                metrics.every(m=>m.scrollWidth <= m.clientWidth+1);
            }"""), width
    page.evaluate("hass.locale.language='en'; refresh()")
    assert chart.locator(".metric.grid .label").text_content() == "Grid import"
    for state, expected in (
        ("0", "0W"),
        ("-12", "—"),
        ("unavailable", "—"),
        ("", "—"),
        ("765", "765W"),
    ):
        page.evaluate("s=>{states['sensor.grid'].state=s; refresh()}", state)
        for card in (chart, values):
            assert card.locator(".metric.grid strong").text_content() == expected
    page.evaluate(
        "states['sensor.grid'].attributes.unit_of_measurement='kWh';refresh()"
    )
    assert values.locator(".metric.grid strong").text_content() == "—"
    assert page.evaluate("calls.length") == 1


def test_tapping_measured_power_and_battery_opens_their_sources(page):
    """A combined PV reading provides a choice of readable meters."""
    page.evaluate("""() => {
        window.opened=[];
        document.addEventListener("hass-more-info", e=>opened.push(e.detail.entityId));
        states["sensor.b"].attributes.friendly_name="Carport <PV>";
        states["sensor.bat"]={entity_id:"sensor.bat",state:"52",attributes:{unit_of_measurement:"%"}};
        for(const el of [chart,values]) el.setConfig({entity:"sensor.all",
          battery_entity:"sensor.bat",battery_forecast_entity:"sensor.prediction"});
        refresh();
    }""")
    for kind in ("pv-forecast-chart", "pv-forecast-values"):
        card = page.locator(kind)
        picker = card.locator(".metric.actual select")
        assert picker.locator("option").last.inner_text() == "Carport <PV>"
        picker.select_option("sensor.b")
        assert picker.input_value() == ""
        card.locator(".metric.soc-value").click()
        card.evaluate('e=>e.setConfig({entity:"sensor.roof"})')
        card.locator(".metric.actual").press("Enter")
        assert page.evaluate("opened.splice(0)") == [
            "sensor.b",
            "sensor.bat",
            "sensor.a",
        ]


def test_chart_colors_match_detail_and_history(page):
    """Keep the live and archived PV series distinct in light and dark themes."""
    page.evaluate("""() => {
        window.full=document.createElement("pv-forecast-planner-card");
        document.body.append(full);
        const attrs=states["sensor.all"].attributes;
        attrs.history_days=1;
        attrs.forecast=Array.from({length:200}, (_,i)=>[
            new Date(now-360000+900000*i).toISOString(),12980]);
        const day={date:"2026-04-14",actual_kwh:123.9,today_kwh:145.77,
          actual:Array(24).fill(2000),today:Array(24).fill(3000)};
        full.setConfig({entity:"sensor.all"});
        window.setTheme=darkMode=>{
            hass.themes={darkMode};
            full.hass={...hass,callWS:async()=>({days:[day]})};
            refresh();
        };
        waiting["sensor.all"].finish();
    }""")
    full = page.locator("pv-forecast-planner-card")
    page.set_viewport_size({"width": 240, "height": 720})
    for dark in (False, True):
        page.evaluate("dark=>setTheme(dark)", dark)
        full.locator('[data-focus="forecast"]').click()
        assert full.evaluate("""e=>{
          const value=e.shadowRoot.querySelector('.value').getBoundingClientRect();
          const toggle=e.shadowRoot.querySelector('.switcher').getBoundingClientRect();
          return value.bottom>toggle.top && e.scrollWidth<=e.clientWidth+1;
        }""")
        forecast, actual = page.locator("pv-forecast-chart .trace").evaluate_all(
            "paths=>paths.map(p=>getComputedStyle(p).stroke)"
        )
        assert forecast != actual
        assert (
            full.locator(".line").evaluate("p=>getComputedStyle(p).stroke") == forecast
        )
        full.locator('[data-focus="history"]').click()
        assert (
            full.locator(".line").evaluate("p=>getComputedStyle(p).stroke") == forecast
        )
        assert (
            full.locator(".plot rect").first.evaluate("p=>getComputedStyle(p).fill")
            == actual
        )
        assert full.evaluate("""e=>{
          const labels=[...e.shadowRoot.querySelectorAll(".key span")];
          return labels[0].offsetTop===labels[1].offsetTop && e.scrollWidth<=e.clientWidth+1;
        }""")
