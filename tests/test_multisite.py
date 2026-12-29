"""Upgrade an existing site, add a second array and exercise the real HA registry."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

DOMAIN = "pv_forecast_planner"


def test_site_total_and_array_lifecycle(tmp_path):
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parents[1] / "custom_components",
        target_is_directory=True,
    )
    asyncio.run(_exercise(tmp_path))


async def _exercise(path):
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
        from custom_components.pv_forecast_planner import coordinator, energy
        from custom_components.pv_forecast_planner.diagnostics import (
            async_get_config_entry_diagnostics,
        )
        from custom_components.pv_forecast_planner.pv.forecast import (
            PvForecastPoint,
            PvForecastResult,
        )

        entry = config_entries.ConfigEntry(
            domain=DOMAIN,
            version=2,
            minor_version=1,
            data={
                "name": "PV Forecast Planner",
                "latitude": 48,
                "longitude": 16,
                "timezone": "Europe/Vienna",
                "panel_azimuth_deg": 180,
                "panel_tilt_deg": 35,
                "model_dir": "@bundled",
                "system_peak_w": 8960,
                "forecast_days": 2,
                "secondary_forecast_model": "icon_eu",
                "refresh_hours": 0,
                "safe_forecast_factor": 0.9,
            },
            options={},
            title="PV Forecast Planner",
            unique_id=DOMAIN,
            source="user",
            disabled_by=config_entries.ConfigEntryDisabler.USER,
            discovery_keys={},
            subentries_data=[],
        )
        await entries.async_add(entry)
        registry = er.async_get(hass)
        uid = entry.entry_id
        for key in ("forecast_power", "safe_forecast_power"):
            registry.async_get_or_create(
                "sensor",
                DOMAIN,
                f"{uid}_{key}",
                suggested_object_id=f"{DOMAIN}_{key}",
                config_entry=entry,
            )
        old_id = f"sensor.{DOMAIN}_forecast_power"
        battery_id = f"sensor.{DOMAIN}_safe_forecast_power"
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        failed = set()

        def curve(config, *, now, weather_cache=None):
            if config.panel_azimuth_deg in failed:
                raise OSError("no weather")
            t = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
            w = 3000 if config.panel_azimuth_deg == 180 else 2000
            points = tuple(
                PvForecastPoint(t + timedelta(minutes=15 * i), w, w * 0.9)
                for i in range(192)
            )
            return PvForecastResult(now, t, w, w * 0.9, w * 0.048, w * 0.0432, points)

        async def settle():
            await hass.async_block_till_done()
            assert entry.state is config_entries.ConfigEntryState.LOADED, entry.state
            if task := entry.runtime_data._request:
                await task
            await hass.async_block_till_done()

        async def refresh():
            await hass.services.async_call(DOMAIN, "update_forecast", {}, blocking=True)

        async def read(entity=None):
            return await hass.services.async_call(
                DOMAIN,
                "get_forecast",
                {"entity_id": entity} if entity else {},
                blocking=True,
                return_response=True,
            )

        def state(eid):
            result = hass.states.get(eid)
            assert result, (eid, hass.states.async_entity_ids("sensor"))
            return result

        def sensor(key):
            return registry.async_get_entity_id(
                "sensor", DOMAIN, f"{uid}_{key}_forecast_power"
            )

        with (
            patch.object(
                coordinator, "async_track_utc_time_change", return_value=lambda: None
            ),
            patch.object(coordinator.dt_util, "utcnow", side_effect=lambda: now),
            patch.object(coordinator, "create_pv_forecast", side_effect=curve) as mock,
        ):
            assert await entries.async_set_disabled_by(uid, None)
            await settle()
            assert entry.title == "PV Forecast"
            assert len(hass.states.async_all("sensor")) == 9
            assert (
                state(old_id).state == "3000.0" and state(battery_id).state == "2700.0"
            )
            # Load the previous 0.3.0 single-curve cache directly on upgrade.
            store = entry.runtime_data.store
            await store.async_save((await store.async_load())["arrays"]["primary"])
            assert await entries.async_reload(uid)
            await settle()
            assert (
                mock.call_count == 1 and state(old_id).attributes["status"] == "cached"
            )
            flow = entries.subentries
            fid = (await flow.async_init((uid, "array"), context={"source": "user"}))[
                "flow_id"
            ]
            await flow.async_configure(
                fid,
                {
                    "array_name": "Carport",
                    "panel_azimuth_deg": 90,
                    "panel_tilt_deg": 10,
                    "model_source": "example",
                },
            )
            failed.add(90)
            await flow.async_configure(fid, {"system_peak_w": 4480})
            await settle()
            sid = next(iter(entry.subentries))
            car = sensor(sid)
            roof = sensor("primary")
            assert registry.async_get(car).config_subentry_id == sid
            assert len(hass.states.async_all("sensor")) == 27
            assert (
                state(old_id).state
                == state(battery_id).state
                == state(car).state
                == "unavailable"
            )
            assert state(roof).state == "3000.0"
            assert (await read(roof))["forecast"][0][1] == 3000
            with pytest.raises(HomeAssistantError):
                await read()
            assert await energy.async_get_solar_forecast(hass, uid) is None
            failed.clear()
            await refresh()
            assert state(old_id).state == "4000.0"
            assert state(battery_id).state == "3600.0"
            assert state(car).state == "1000.0"
            assert state(old_id).attributes["pv_array_count"] == 2
            assert state(old_id).attributes["pv_array_id"] == "total"
            assert state(car).attributes["pv_array_name"] == "Carport"
            assert state(car).attributes["pv_array_id"] == sid
            assert state(roof).attributes["pv_array_id"] == "primary"
            assert state(battery_id).attributes["next_24h_kwh"] == 86.4
            assert (await read())["forecast"][0][1] == 4000
            assert (await read(car))["safe_forecast"][0][1] == 900
            with pytest.raises(HomeAssistantError):
                await read("sensor.not_a_forecast")
            result = await energy.async_get_solar_forecast(hass, uid)
            assert set(result["wh_hours"].values()) == {1000}
            diag = await async_get_config_entry_diagnostics(hass, entry)
            assert diag["array_count"] == 2 and "Carport" not in str(diag)
            # A failed second source can bridge the outage until its own expiry.
            cutoff = entry.runtime_data.expires_at
            now += timedelta(hours=1)
            failed.add(90)
            with pytest.raises(HomeAssistantError):
                await refresh()
            assert state(old_id).attributes["status"] == "cached"
            assert state(roof).attributes["status"] == "fresh"
            assert entry.runtime_data.expires_at == cutoff
            assert await entries.async_reload(uid)
            await settle()
            assert state(old_id).state == "4000.0"
            now = cutoff
            with pytest.raises(HomeAssistantError):
                await read()
            assert await energy.async_get_solar_forecast(hass, uid) is None
            await entry.runtime_data._tick(now)
            assert state(battery_id).state == "unavailable"
            assert state(roof).state == "3000.0"
            failed.clear()
            await refresh()
            assert state(old_id).attributes["status"] == "fresh"
            assert entries.async_remove_subentry(entry, sid)
            await settle()
            assert state(old_id).state == "3000.0"
            assert state(battery_id).state == "2700.0"
            assert not registry.async_get(car) and not registry.async_get(roof)
            assert not dr.async_get(hass).async_get_device_by_identifier(
                (DOMAIN, f"{uid}_primary"), uid
            )
            assert len(hass.states.async_all("sensor")) == 9
            assert await entries.async_unload(uid)
    finally:
        await hass.async_stop(force=True)
