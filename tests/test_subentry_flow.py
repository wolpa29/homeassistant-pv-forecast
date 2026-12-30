# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Exercise the Home Assistant array flows without weather or live devices."""

import asyncio
from pathlib import Path

import probatio as vol
import pytest
from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.helpers import translation

DOMAIN = "pv_forecast_planner"
ROOT = Path(__file__).resolve().parents[1] / "custom_components"


def test_array_flows(tmp_path):
    (tmp_path / "custom_components").symlink_to(ROOT, target_is_directory=True)
    asyncio.run(_exercise(tmp_path))


async def _exercise(path):
    hass = core.HomeAssistant(str(path))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    entries = hass.config_entries = config_entries.ConfigEntries(hass, {})
    try:
        await loader.async_get_custom_components(hass)
        assert await bootstrap.async_load_base_functionality(hass)
        await hass.config.async_set_time_zone("Europe/Vienna")
        await hass.async_start()

        initial = await entries.flow.async_init(DOMAIN, context={"source": "user"})
        angles = {"panel_azimuth_deg": 210, "panel_tilt_deg": 30}
        defaults = initial["data_schema"](angles)
        assert defaults["name"] == "PV Forecast"
        assert defaults["array_name"] == "PV 1"
        invalid = await entries.flow.async_configure(
            initial["flow_id"], {"array_name": " ", **angles}
        )
        assert invalid["errors"]["array_name"] == "invalid_name"
        entries.flow.async_abort(initial["flow_id"])

        # Keep this pre-upgrade site offline. Config updates must still notify
        # the same listener used to reload active sites.
        entry = config_entries.ConfigEntry(
            domain=DOMAIN,
            version=2,
            minor_version=1,
            data={
                "name": "PV Forecast Planner",
                "latitude": 48,
                "longitude": 16,
                "timezone": "Europe/Vienna",
                "panel_azimuth_deg": 170,
                "panel_tilt_deg": 33,
                "model_dir": "@bundled",
                "system_peak_w": 6200,
                "forecast_days": 2,
                "secondary_forecast_model": "icon_eu",
            },
            options={"refresh_hours": 0},
            title="PV Forecast Planner",
            unique_id=DOMAIN,
            source="user",
            disabled_by=config_entries.ConfigEntryDisabler.USER,
            discovery_keys={},
            subentries_data=[],
        )
        await entries.async_add(entry)
        updates = []

        async def changed(hass, updated):
            updates.append(len(updated.subentries))

        entry.add_update_listener(changed)
        flows = entries.subentries

        async def start(**context):
            result = await flows.async_init(
                (entry.entry_id, "array"), context={"source": "user", **context}
            )
            return result["flow_id"]

        async def site_options():
            opts = await entries.options.async_init(entry.entry_id)
            return await entries.options.async_configure(
                opts["flow_id"], {"next_step_id": "site"}
            )

        fid = await start()
        for name, reason in [(" ", "invalid_name"), (" pv 1 ", "duplicate_name")]:
            error = await flows.async_configure(fid, {"array_name": name, **angles})
            assert error["errors"]["array_name"] == reason
        model = await flows.async_configure(
            fid,
            {"array_name": " Carport ", "panel_azimuth_deg": 90, "panel_tilt_deg": 8},
        )
        assert model["step_id"] == "model"
        with pytest.raises(vol.Invalid):
            model["data_schema"]({"system_peak_w": 0})
        with pytest.raises(vol.Invalid):
            model["data_schema"]({})
        pending = await start()
        await flows.async_configure(pending, {"array_name": "carport", **angles})
        await flows.async_configure(fid, {"system_peak_w": 2400})
        # Another open configuration cannot add the same name.
        conflict = await flows.async_configure(pending, {"system_peak_w": 3000})
        assert conflict["step_id"] == "user"
        assert conflict["errors"]["array_name"] == "duplicate_name"
        flows.async_abort(pending)
        await hass.async_block_till_done()
        assert updates == [1]
        (carport,) = entry.get_subentries_of_type("array")
        assert carport.title == "Carport"
        assert carport.data == {
            "panel_azimuth_deg": 90,
            "panel_tilt_deg": 8,
            "system_peak_w": 2400,
            "model_dir": "@bundled",
        }
        array_id = carport.subentry_id

        site = await site_options()
        assert site["data_schema"]({})["array_name"] == "PV 1"
        sfid = site["flow_id"]
        duplicate = await entries.options.async_configure(
            sfid, {"array_name": "carport"}
        )
        assert duplicate["errors"]["array_name"] == "duplicate_name"
        site_model = await entries.options.async_configure(
            sfid, {"array_name": " Roof "}
        )
        assert site_model["data_schema"]({})["system_peak_w"] == 6200
        await entries.options.async_configure(sfid, {})
        await hass.async_block_till_done()
        assert entry.options["array_name"] == "Roof"
        assert "safe_forecast_factor" not in entry.options
        assert entry.options["refresh_hours"] == 0
        assert entry.options["panel_azimuth_deg"] == 170

        fid = await start(source="reconfigure", subentry_id=array_id)
        err = await flows.async_configure(fid, {"array_name": "roof"})
        assert err["errors"]["array_name"] == "duplicate_name"
        updated = await flows.async_configure(fid, {"array_name": "Garage"})
        assert updated["data_schema"]({})["system_peak_w"] == 2400
        result = await flows.async_configure(fid, {"system_peak_w": 3500})
        await hass.async_block_till_done()
        assert result["reason"] == "reconfigure_successful"
        assert entry.subentries[array_id].title == "Garage"
        assert entry.subentries[array_id].data["system_peak_w"] == 3500
        assert entry.subentries[array_id].data["panel_tilt_deg"] == 8

        fid = await start()
        invalid = await flows.async_configure(fid, {"array_name": "GARAGE", **angles})
        assert invalid["errors"]["array_name"] == "duplicate_name"
        await flows.async_configure(
            fid, {"array_name": "South", "model_source": "local", **angles}
        )
        for value, key, reason in [
            ("relative", "model_dir", "absolute_path"),
            ("@bundled", "model_dir", "absolute_path"),
            (str(path / "missing"), "base", "invalid_model"),
        ]:
            bad = await flows.async_configure(fid, {"model_dir": value})
            assert bad["errors"][key] == reason
        model_path = str(ROOT / DOMAIN / "models" / "default")
        await flows.async_configure(fid, {"model_dir": model_path})
        await hass.async_block_till_done()
        assert len(entry.subentries) == 2
        south = next(
            item for item in entry.subentries.values() if item.title == "South"
        )
        assert south.data["system_peak_w"] == 0
        assert south.data["model_dir"] == model_path

        stale = await start(source="reconfigure", subentry_id=array_id)
        await flows.async_configure(stale, {"array_name": "New garage"})
        assert entries.async_remove_subentry(entry, array_id)
        await hass.async_block_till_done()
        removed = await flows.async_configure(stale, {"system_peak_w": 4200})
        assert removed["reason"] == "array_removed"
        assert entry.get_subentries_of_type("array") == [south]
        assert updates == [1, 1, 1, 2, 1]

        for language in ("de", "en"):
            labels = await translation.async_get_translations(
                hass, language, "config_subentries", [DOMAIN]
            )
            assert any(".array.initiate_flow.user" in key for key in labels)
    finally:
        await hass.async_stop(force=True)
