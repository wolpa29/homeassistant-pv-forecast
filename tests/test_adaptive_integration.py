# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Run two adaptive arrays on HA Core with synthetic weather and Recorder data."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

DOMAIN = "pv_forecast_planner"
ROOF = "sensor.roof_inverter"
CAR = "sensor.carport_inverter"
HOUR = timedelta(hours=1)
DAY = 24 * HOUR
START = datetime(2026, 5, 19, 22, tzinfo=UTC)  # Midnight in Vienna.


def _site(mixed):
    def array(name, sensor, peak, limit, azimuth, tilt):
        return {
            "array_name": name,
            "model_dir": "@adaptive",
            "system_peak_w": peak,
            "inverter_limit_w": limit,
            "panel_azimuth_deg": azimuth,
            "panel_tilt_deg": tilt,
            "production_entity": sensor,
        }

    return config_entries.ConfigEntry(
        domain=DOMAIN,
        version=2,
        minor_version=1,
        disabled_by=config_entries.ConfigEntryDisabler.USER,
        title="PV Forecast",
        unique_id=DOMAIN,
        source="user",
        data={
            **array("Roof", ROOF, 6000, 3200, 180, 35),
            "latitude": 48,
            "longitude": 16,
            "timezone": "Europe/Vienna",
            "forecast_days": 2,
            "secondary_forecast_model": "icon_eu",
            "safe_forecast_factor": 0.9,
            "refresh_hours": 0,
        },
        options={"model_dir": "@bundled", "system_peak_w": 8960} if mixed else {},
        discovery_keys={},
        subentries_data=[
            {
                "subentry_type": "array",
                "title": "Carport",
                "unique_id": None,
                "data": array("Carport", CAR, 3000, 1500, 90, 10),
            }
        ],
    )


@pytest.mark.parametrize(
    "mixed", [False, True], ids=["learning", "xgboost-monitor-and-learning"]
)
def test_adaptive_arrays_on_home_assistant(tmp_path, mixed):
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parents[1] / "custom_components",
        target_is_directory=True,
    )
    asyncio.run(_exercise(tmp_path, mixed))


async def _exercise(path, mixed):
    hass = core.HomeAssistant(str(path))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    entries = hass.config_entries = config_entries.ConfigEntries(hass, {})
    try:
        await loader.async_get_custom_components(hass)
        assert await bootstrap.async_load_base_functionality(hass)
        for domain in ("persistent_notification", "homeassistant", "sensor"):
            assert await setup.async_setup_component(hass, domain, {})
        await hass.config.async_set_time_zone("Europe/Vienna")
        await hass.async_start()
        from custom_components.pv_forecast_planner import coordinator, energy, learning
        from custom_components.pv_forecast_planner.pv.forecast import PvForecastPoint
        from custom_components.pv_forecast_planner.timeline import STEP, from_points

        def imported(config, *, now):
            # A pre-existing XGBoost array may be monitored but must never
            # receive the new array's weather or near-term corrections.
            assert mixed and config.panel_tilt_deg == 35
            points = []
            for i in range(192):
                t = now + i * STEP
                watts = 2600 if 5 <= t.hour < 16 else 0
                points.append(PvForecastPoint(t, watts))
            return from_points(now, tuple(points))

        entry = _site(mixed)
        uid = entry.entry_id
        car = next(iter(entry.subentries))
        registry = er.async_get(hass)
        for name in (ROOF, CAR):
            assert (
                registry.async_get_or_create(
                    "sensor", "test_meter", name, suggested_object_id=name.split(".")[1]
                ).entity_id
                == name
            )
        now = START
        live_models = ["icon_eu", "gfs_global"]

        def weather(config, start, stop, *, archive=False, previous=None):
            # One request per site for both arrays. Archive availability is limited.
            first = max(start, START - 20 * DAY)
            rows = {}
            for i in range((stop - first) // HOUR):
                t = first + i * HOUR
                solar = (750, 700, 140) if 5 <= t.hour < 16 else (0, 0, 0)
                rows[t] = (*solar, 20, 20, 7.2, 0)
            sources = ["icon_eu", "gfs_global"] if archive else live_models
            return dict.fromkeys(sources, rows)

        async def measured(_hass, entity, start, stop):
            entity = entity.removesuffix("_moved")
            assert stop - start == (61 if mixed and entity == ROOF else 366) * DAY
            first = START - {ROOF: 20, CAR: 3}[entity] * DAY
            watts = {ROOF: 3000, CAR: 1200}[entity]
            stamps = (first + i * HOUR for i in range((stop - first) // HOUR))
            return {t: watts if 5 <= t.hour < 16 else 0 for t in stamps}

        async def recent(_hass, entity, start, stop):
            if entity == ROOF and stop == START + 12 * HOUR:
                return {stop - timedelta(minutes=m): 500 for m in (5, 10, 15)}
            return {}

        def state(key="total", kind="forecast_power"):
            prefix = uid if key == "total" else f"{uid}_{key}"
            entity = registry.async_get_entity_id("sensor", DOMAIN, f"{prefix}_{kind}")
            assert entity, (key, kind)
            return hass.states.get(entity)

        async def settle():
            await hass.async_block_till_done()
            assert entry.state is config_entries.ConfigEntryState.LOADED, entry.state
            if task := entry.runtime_data._request:
                await task
            await hass.async_block_till_done()

        async def refresh():
            await hass.services.async_call(DOMAIN, "update_forecast", {}, blocking=True)

        with (
            patch.object(coordinator.dt_util, "utcnow", side_effect=lambda: now),
            patch.object(
                coordinator, "async_track_utc_time_change", return_value=lambda: None
            ),
            patch.object(learning, "fetch_sources", side_effect=weather) as fetch,
            patch.object(learning, "async_read_power", side_effect=measured),
            patch.object(learning, "async_read_recent", side_effect=recent),
            patch.object(coordinator, "create_pv_forecast", side_effect=imported),
        ):
            await entries.async_add(entry)
            # Test a site upgraded with all three sensors renamed by the user.
            retired = [
                registry.async_get_or_create(
                    "sensor",
                    DOMAIN,
                    f"{prefix}_safe_forecast_power",
                    config_entry=entry,
                    config_subentry_id=car if prefix.endswith(f"_{car}") else None,
                    suggested_object_id=f"renamed_{i}",
                ).entity_id
                for i, prefix in enumerate((uid, f"{uid}_primary", f"{uid}_{car}"))
            ]
            assert await entries.async_set_disabled_by(uid, None)
            await settle()
            assert entry.minor_version == 2 and "safe_forecast_factor" not in entry.data
            assert all(registry.async_get(e) is None for e in retired)
            assert len(er.async_entries_for_config_entry(registry, uid)) == 24
            assert fetch.call_count == 2  # One archive, one live forecast.
            roof = state("primary").attributes
            port = state(car).attributes
            total = state().attributes
            assert total["status"] == "fresh" and total["pv_array_count"] == 2
            assert total["history_days"] == 0
            if mixed:
                assert roof["learning_mode"] == "monitor"
                assert roof["learning_model"] == "xgboost"
                assert port["learning_mode"] == "adaptive"
                now += 12 * HOUR
                await entry.runtime_data._tick(now)
                assert float(state("primary").state) == 2600
                assert float(state().state) == pytest.approx(
                    2600 + float(state(car).state), abs=0.1
                )
                now = START + DAY
                await entry.runtime_data._tick(now)
                assert state().attributes["history_days"] == 1
                assert entry.runtime_data.histories["total"][0][
                    "today_kwh"
                ] == pytest.approx(total["today_remaining_kwh"], abs=0.002)
                assert await entries.async_unload(uid)
                return
            assert roof["learning_mode"] == port["learning_mode"] == "adaptive"
            assert roof["learning_weather"] == port["learning_weather"] == "blend"
            assert roof["learning_model"] == "blend" and roof["learning_days"] == 20
            assert roof["learning_status"] == "ready"
            assert port["learning_model"] == "physics" and port["learning_days"] == 3
            assert port["learning_status"] == "warming_up"
            assert max(w for _, w in port["forecast"]) == 1500
            assert 0 < max(w for _, w in roof["forecast"]) <= 3200
            for key in ("total_energy_kwh", "today_remaining_kwh", "tomorrow_kwh"):
                assert total[key] == pytest.approx(roof[key] + port[key], abs=0.002)
            assert "safe_factor" not in total
            assert total["forecast_format"] == ["datetime", "pv_power_w"]
            daily = float(state(kind="energy_tomorrow").state)
            assert daily == pytest.approx(total["tomorrow_kwh"], abs=0.001)
            dashboard = (await energy.async_get_solar_forecast(hass, uid))["wh_hours"]
            assert len(dashboard) == 192
            assert sum(dashboard.values()) / 1000 == pytest.approx(
                total["total_energy_kwh"], abs=0.001
            )

            # Fresh readings affect only their own array and the near-term sum.
            now += 12 * HOUR
            await entry.runtime_data._tick(now)
            assert float(state("primary").state) < roof["forecast"][48][1]
            assert float(state(car).state) == port["forecast"][48][1]
            assert state().attributes["forecast"][54:] == total["forecast"][54:]
            assert fetch.call_count == 2

            # Earlier issued blocks survive a weather refresh. Intervals that
            # have no observation are not fabricated or summed partially.
            trace = entry.runtime_data.trace
            previous = START + 11 * HOUR
            for key, power in (("primary", 1200), (car, 800)):
                trace.points[key][previous] = power
                trace.points[key][START - STEP] = power
            trace.points[car][previous + STEP] = 100
            await refresh()
            hours = (await energy.async_get_solar_forecast(hass, uid))["wh_hours"]
            assert hours[previous.isoformat()] == 500
            assert (previous + STEP).isoformat() not in hours
            assert (START - STEP).isoformat() not in hours
            assert now.isoformat() in hours

            # A local midnight tick records yesterday before the next manual refresh.
            now = START + DAY
            await entry.runtime_data._tick(now)
            assert state().attributes["history_days"] == 1
            yesterday = entry.runtime_data.histories["total"][0]
            assert yesterday["actual_kwh"] == pytest.approx(11 * (3.0 + 1.2))
            assert yesterday["today_kwh"] == pytest.approx(
                total["today_remaining_kwh"], abs=0.001
            )
            assert yesterday["tomorrow_kwh"] is None
            await refresh()
            assert state("primary").attributes["learning_days"] == 21
            assert state(car).attributes["learning_days"] == 4

            # Restoring both curves and their original comparison needs no network.
            calls = fetch.call_count
            saved = state().attributes["forecast"]
            assert await entries.async_reload(uid)
            await settle()
            assert fetch.call_count == calls
            assert state().attributes["status"] == "cached"
            assert state().attributes["forecast"] == saved
            assert state().attributes["history_days"] == 1
            assert state("primary").attributes["learning_model"] == "blend"
            assert state("primary").attributes["learning_days"] == 21
            assert state(car).attributes["learning_status"] == "warming_up"

            # Real HA entity registry events on both primary and subentry meters.
            for old, key in ((ROOF, "primary"), (CAR, car)):
                before = entry.runtime_data
                registry.async_update_entity(old, new_entity_id=old + "_moved")
                await settle()
                assert entry.runtime_data is not before
                assert entry.runtime_data.production[key] == old + "_moved"
                assert entry.runtime_data.learning.keys == before.learning.keys
                assert entry.runtime_data.learning.site_key == before.learning.site_key
                assert entry.runtime_data.learning.archive == before.learning.archive
                assert entry.runtime_data.trace.points[key] == before.trace.points[key]
                assert state().attributes["history_days"] == 1
                assert state().attributes["forecast"] == saved
                assert fetch.call_count == calls

            live_models.clear()
            with pytest.raises(HomeAssistantError):
                await refresh()
            assert state().attributes["status"] == "cached"
            assert state().attributes["forecast"] == saved
            assert await energy.async_get_solar_forecast(hass, uid)
            now = entry.runtime_data.expires_at
            await entry.runtime_data._tick(now)
            for key in ("total", "primary", car):
                assert state(key).state == "unavailable"
            assert await energy.async_get_solar_forecast(hass, uid) is None

            # One recovered weather source is sufficient for both arrays.
            live_models.append("gfs_global")
            await refresh()
            assert state().attributes["status"] == "fresh"
            assert state(car).attributes["learning_weather"] == "gfs_global"
            assert await energy.async_get_solar_forecast(hass, uid)
            assert await entries.async_unload(uid)
    finally:
        await hass.async_stop(force=True)
