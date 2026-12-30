# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Optional local browser test. Install Playwright and its Chromium build to run."""

import os
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
CARD = (
    Path(__file__).resolve().parents[1]
    / "custom_components/pv_forecast_planner/www/card.js"
)


def test_history_card() -> None:
    """Keep live sensor updates, missing slots and delayed responses independent."""
    with playwright.sync_playwright() as pw:
        executable = (
            os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or pw.chromium.executable_path
        )
        if not Path(executable).is_file():
            pytest.skip("install Chromium with playwright install chromium")
        browser = pw.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 320, "height": 780})
            page.set_default_timeout(3000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_content("<pv-forecast-planner-card></pv-forecast-planner-card>")
            page.add_script_tag(path=str(CARD))
            page.evaluate(
                """() => {
                    const card = document.querySelector("pv-forecast-planner-card");
                    const attrs = {
                        pv_site_id:"demo", pv_array_count:2, history_days:2,
                        forecast_format:["datetime","pv_power_w"],
                        forecast:[[new Date(Math.floor(Date.now()/900000)*900000).toISOString(), 1234]]
                    };
                    const states = {};
                    for (const id of ["total","primary","east"]) {
                        const entity_id = "sensor."+id;
                        states[entity_id] = {entity_id,state:"1234", attributes:{
                            ...attrs, pv_array_id:id, pv_array_name:id,
                            learning_model:"<script>", learning_mode:"adaptive"
                        }};
                    }
                    window.calls = [];
                    window.waiting = {};
                    const callWS = request => new Promise(resolve => {
                        calls.push(request);
                        waiting[request.entity_id] = value => {
                            const hours = Array(24).fill(0); hours[12] = value*1000;
                            const d = {actual_kwh:value, actual:hours, today_kwh:value,
                                today:hours, tomorrow:hours, tomorrow_kwh:value};
                            resolve({days:[{...d, date:"2026-03-08",
                                tomorrow_generated_at:"2026-03-07T10:42:00Z"},
                                {...d, date:"2026-03-09", tomorrow_kwh:null, tomorrow:[]}]});
                        };
                    });
                    card.setConfig({entity:"sensor.total",obsolete_option:"sensor.old"});
                    window.refresh = () => card.hass = {states, locale:{language:"en"},
                        config:{time_zone:"Europe/Vienna"}, callWS};
                    refresh();
                }"""
            )
            card = page.locator("pv-forecast-planner-card")
            card.get_by_text("History", exact=True).wait_for()
            assert page.evaluate("calls.length") == 0
            assert card.locator(".plot .line").count() == 1
            assert (
                card.locator(".plot path[stroke-dasharray]:not(.guide path)").count()
                == 0
            )
            card.locator(".plot").press("Home")
            assert len(card.locator(".tip").inner_text().splitlines()) == 1
            assert "1.23 kW" in card.locator(".tip").inner_text()
            card.get_by_text("History", exact=True).click()
            card.get_by_text("east", exact=True).click()
            page.evaluate("refresh()")
            assert page.evaluate("calls") == [
                {"type": "pv_forecast_planner/history", "entity_id": f"sensor.{name}"}
                for name in ("total", "east")
            ]
            page.evaluate("waiting['sensor.east'](2)")
            card.locator(".history .plot").wait_for()
            page.evaluate("waiting['sensor.total'](5)")
            assert card.locator(".foot strong").first.inner_text() == "2 kWh"
            card.get_by_text("Day before").click()
            assert card.locator(".foot strong").nth(1).inner_text() == "—"
            assert card.locator(".foot strong").last.inner_text() == "—"
            assert "Forecast issued" not in card.locator(".history-note").inner_text()
            card.locator(".plot").press("End")
            assert "Forecast —" in card.locator(".tip").inner_text()
            card.get_by_label("Previous day").click()
            assert "11:42" in card.locator(".history-note").inner_text()
            assert card.locator(".foot strong").nth(1).inner_text() == "2 kWh"
            assert page.evaluate("calls.length") == 2
            assert card.locator("script").count() == 0
            assert card.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
            assert not errors
        finally:
            browser.close()
