# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Offline Home Assistant Core integration test. No network or physical devices."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import probatio
import pytest
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.components.recorder.db_schema import StateAttributes
from homeassistant.const import __version__
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import translation

DOMAIN = "pv_forecast_planner"
POWER = "sensor.pv_forecast_power"
PLAN = f"sensor.{DOMAIN}_load_plan"


def test_home_assistant(tmp_path):
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parents[1] / "custom_components",
        target_is_directory=True,
    )
    asyncio.run(_exercise(tmp_path))


@pytest.mark.parametrize("case", ["data", "options", "subentry", "cleared"])
def test_influx_reference_migration(tmp_path, caplog, case):
    """Drop the old entry ID without resolving it. A cleared option stays silent."""

    async def migrate():
        from custom_components.pv_forecast_planner import async_migrate_entry

        hass = core.HomeAssistant(str(tmp_path))
        loader.async_setup(hass)
        entries = hass.config_entries = config_entries.ConfigEntries(hass, {})
        try:
            assert await bootstrap.async_load_base_functionality(hass)
            await hass.async_start()
            old = "influx_entry_id"
            private_id = "private-foreign-id"
            data = {"array_name": "Roof"}
            options = {"forecast_days": 3}
            car_data = {"system_peak_w": 9600}
            if case in ("data", "cleared"):
                data[old] = private_id
            if case in ("options", "cleared"):
                options[old] = private_id if case == "options" else ""
            if case == "subentry":
                car_data[old] = private_id
            entry = config_entries.ConfigEntry(
                domain=DOMAIN,
                version=2,
                minor_version=2,
                disabled_by=config_entries.ConfigEntryDisabler.USER,
                title="Roof",
                unique_id=DOMAIN,
                source="user",
                data=data,
                options=options,
                discovery_keys={},
                subentries_data=[
                    {
                        "subentry_type": "array",
                        "title": "Carport",
                        "unique_id": None,
                        "data": car_data,
                    }
                ],
            )
            await entries.async_add(entry)
            car = next(iter(entry.subentries))
            with patch.object(entries, "async_get_entry", return_value=None) as lookup:
                assert await async_migrate_entry(hass, entry)
                assert await async_migrate_entry(hass, entry)
                lookup.assert_not_called()
            assert (entry.version, entry.minor_version) == (2, 3)
            assert entry.data == {"array_name": "Roof"}
            assert entry.options == {"forecast_days": 3}
            assert entry.subentries[car].data == {"system_peak_w": 9600}
            warnings = caplog.text.count("PV Forecast now uses Recorder")
            assert warnings == (0 if case == "cleared" else 1)
            assert private_id not in caplog.text
        finally:
            await hass.async_stop(force=True)

    asyncio.run(migrate())


async def _exercise(path):
    print("HA", __version__)
    hass = core.HomeAssistant(str(path))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    try:
        await loader.async_get_custom_components(hass)
        assert await bootstrap.async_load_base_functionality(hass)
        for domain in ["persistent_notification", "homeassistant", "sensor"]:
            assert await setup.async_setup_component(hass, domain, {})
        await hass.config.async_set_time_zone("Europe/Vienna")
        await hass.async_start()
        from custom_components.pv_forecast_planner import coordinator, energy
        from custom_components.pv_forecast_planner.pv.forecast import (
            PvForecastPoint,
            PvForecastResult,
        )

        now = datetime.now(UTC)
        t = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
        points = tuple(
            PvForecastPoint(t + timedelta(minutes=15 * i), 4000.0) for i in range(192)
        )

        def curve(*args, **kwargs):
            return PvForecastResult(datetime.now(UTC), t, 4000, 192, points)

        async def service(name, **kwargs):
            return await hass.services.async_call(
                DOMAIN, name, {}, blocking=True, **kwargs
            )

        with patch.object(coordinator, "create_pv_forecast", side_effect=curve) as mock:
            flows = hass.config_entries.flow
            user = await flows.async_init(DOMAIN, context={"source": "user"})
            assert user["step_id"] == "user", user

            def as_form(step):
                return {
                    field["name"]: field
                    for field in probatio.to_field_list(
                        step["data_schema"], custom_serializer=cv.custom_serializer
                    )
                }

            assert "number" in as_form(user)["panel_tilt_deg"]["selector"]
            assert "location" in as_form(user)["location"]["selector"]
            fid = user["flow_id"]
            angles = {"panel_azimuth_deg": 120, "panel_tilt_deg": 23}
            bad = await flows.async_configure(
                fid, {"timezone": "Nowhere/Nowhere", **angles}
            )
            assert bad["errors"].get("timezone") == "invalid_timezone"
            model = await flows.async_configure(
                fid, {"model_source": "local", **angles}
            )
            assert model["step_id"] == "model"
            bad = await flows.async_configure(fid, {"model_dir": str(path / "missing")})
            assert bad["errors"].get("base") == "invalid_model"
            flows.async_abort(fid)
            fid = (await flows.async_init(DOMAIN, context={"source": "user"}))[
                "flow_id"
            ]
            await flows.async_configure(fid, {"model_source": "example", **angles})
            valid = await flows.async_configure(fid, {"system_peak_w": 8960})
            assert valid["step_id"] == "forecast", valid
            result = await flows.async_configure(fid, {"refresh_hours": 0})
            entry = result["result"]
            await hass.async_block_till_done()
            assert entry.state is config_entries.ConfigEntryState.LOADED, entry.state
            target = entry.runtime_data
            if target._request:
                await target._request
            print(
                "states",
                [(s.entity_id, s.state) for s in hass.states.async_all("sensor")],
            )
            assert hass.states.get(POWER).state == "4000.0"
            assert hass.states.get(POWER).attributes["next_24h_kwh"] == 96.0
            assert hass.states.get(POWER).attributes["peak_today_w"] == 4000
            stored = StateAttributes.shared_attrs_bytes_from_event(
                SimpleNamespace(data={"new_state": hass.states.get(POWER)}), None
            )
            assert b'"forecast":' not in stored and b'"today_remaining_kwh":' in stored
            from custom_components.pv_forecast_planner.diagnostics import (
                async_get_config_entry_diagnostics,
            )

            diagnostic = await async_get_config_entry_diagnostics(hass, entry)
            assert (
                diagnostic["point_count"] == 192
                and not {"latitude", "longitude", "model_dir"} & diagnostic.keys()
            )
            result = await energy.async_get_solar_forecast(hass, entry.entry_id)
            assert result["wh_hours"][t.isoformat()] == 1000
            assert (
                len((await service("get_forecast", return_response=True))["forecast"])
                == 192
            )
            for lang in ("de", "en"):
                labels = await translation.async_get_translations(
                    hass, lang, "config", [DOMAIN]
                )
                assert len(labels) > 10, (lang, labels)
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert hass.states.get(PLAN) is None
            assert not hass.services.has_service(DOMAIN, "update_load_plan")
            assert not hass.services.has_service(DOMAIN, "run_due_load_events")
            assert hass.states.get(POWER).attributes["status"] == "cached"
            assert mock.call_count == 1
            target = entry.runtime_data
            gate = asyncio.Event()
            entered = asyncio.Event()

            async def delay():
                entered.set()
                await gate.wait()
                return curve()

            with patch.object(
                target, "_async_update_data", side_effect=delay
            ) as request:
                tasks = [
                    asyncio.create_task(service("update_forecast")) for _ in range(2)
                ]
                await asyncio.wait_for(entered.wait(), 3)
                assert all(not task.done() for task in tasks)
                gate.set()
                await asyncio.gather(*tasks)
                assert request.call_count == 1
            mock.side_effect = ValueError("weather")
            with pytest.raises(HomeAssistantError):
                await service("update_forecast")
            assert not target.last_update_success
            await target._tick(datetime.now(UTC))
            assert not target.last_update_success and target.status == "cached"
            assert hass.states.get(POWER).state == "4000.0"
            mock.side_effect = curve
            await service("update_forecast")
            assert entry.runtime_data.last_update_success
            options = hass.config_entries.options
            flow = await options.async_init(entry.entry_id)
            fid = flow["flow_id"]
            form = await options.async_configure(fid, {"next_step_id": "forecast"})
            assert "safe_forecast_factor" not in as_form(form)
            await options.async_configure(fid, {"forecast_days": 3, "refresh_hours": 0})
            await hass.async_block_till_done()
            assert entry.runtime_data.cfg["forecast_days"] == 3
            if entry.runtime_data._request:
                await entry.runtime_data._request
            assert mock.call_count == 4
            assert await hass.config_entries.async_unload(entry.entry_id)
            with pytest.raises(HomeAssistantError):
                await service("update_forecast")
            assert hass.services.has_service(DOMAIN, "update_forecast")
            assert await energy.async_get_solar_forecast(hass, entry.entry_id) is None
            await hass.config_entries.async_remove(entry.entry_id)
            await migration(hass, entry)
    finally:
        await hass.async_stop(force=True)


async def migration(hass, original):
    """Retire removed entities while keeping names and the original PV identifier."""
    data = dict(original.data)
    data["model_dir"] = str(
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / DOMAIN
        / "models"
        / "default"
    )
    for option in ("refresh_hours", "system_peak_w"):
        data.pop(option, None)
    entry = config_entries.ConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        data=data,
        options={"safe_forecast_factor": 0.90},
        title="Dach",
        unique_id=DOMAIN,
        source="user",
        disabled_by=config_entries.ConfigEntryDisabler.USER,
        discovery_keys={},
        subentries_data=[],
    )
    await hass.config_entries.async_add(entry)
    registry = er.async_get(hass)
    sensors = {}
    for key in ("forecast_power", "safe_forecast_power", "load_plan"):
        sensors[key] = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_{key}",
            suggested_object_id=f"previous_{key}",
            config_entry=entry,
        ).entity_id
    legacy_file = Path(hass.config.path(DOMAIN, "loads.yaml"))
    legacy_file.parent.mkdir(exist_ok=True)
    legacy_file.write_text("arbitrary: untouched")
    assert await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    if entry.runtime_data._request:
        await entry.runtime_data._request
    assert entry.version == 2 and entry.runtime_data.cfg["refresh_hours"] == 0
    assert not registry.async_get(sensors["load_plan"])
    assert hass.states.get(sensors["forecast_power"]).state == "4000.0"
    assert not registry.async_get(sensors["safe_forecast_power"])
    assert "safe_forecast_factor" not in entry.options
    assert entry.minor_version == 3
    assert legacy_file.read_text() == "arbitrary: untouched"
    assert not hass.services.has_service(DOMAIN, "run_due_load_events")
    assert await hass.config_entries.async_unload(entry.entry_id)
