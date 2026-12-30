# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Offline Home Assistant flow tests for selecting per-array production data."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import probatio as vol
import pytest
from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import translation

DOMAIN = "pv_forecast_planner"
ROOT = Path(__file__).resolve().parents[1] / "custom_components"
PRODUCTION = "production_entity"
PEAK = "system_peak_w"
INFLUX = "influx_entry_id"
NORTH_FLAT = {"panel_azimuth_deg": 0, "panel_tilt_deg": 0}
EAST = {"panel_azimuth_deg": 96.5, "panel_tilt_deg": 12}
PLANE = "second_plane"
FLAT = {"second_peak_w": 4000, "second_azimuth_deg": 0, "second_tilt_deg": 0}
WEST = {"second_peak_w": 2000, "second_azimuth_deg": 270.5, "second_tilt_deg": 28.5}


def test_learning_flow(tmp_path):
    (tmp_path / "custom_components").symlink_to(ROOT, target_is_directory=True)
    asyncio.run(_run(tmp_path, _exercise))


def test_second_plane(tmp_path):
    (tmp_path / "custom_components").symlink_to(ROOT, target_is_directory=True)
    asyncio.run(_run(tmp_path, _planes))


def test_statistics_warning(tmp_path):
    (tmp_path / "custom_components").symlink_to(ROOT, target_is_directory=True)
    asyncio.run(_run(tmp_path, _warning))


@pytest.mark.parametrize("version", ["1", "2"])
def test_influx_opt_in(tmp_path, version):
    (tmp_path / "custom_components").symlink_to(ROOT, target_is_directory=True)
    asyncio.run(_run(tmp_path, _influx_flow, version))


def _form(step):
    return {
        field["name"]: field
        for field in vol.to_field_list(
            step["data_schema"], custom_serializer=cv.custom_serializer
        )
    }


def _check_angles(step, saved=None):
    """New arrays need two explicit angles. Reconfiguration keeps both, even 0°."""
    fields = _form(step)
    assert INFLUX not in fields
    schema = step["data_schema"]
    for key in NORTH_FLAT:
        assert fields[key]["required"]
        if saved is not None:
            assert fields[key]["default"] == schema({})[key] == saved[key]
            continue
        assert "default" not in fields[key]
        assert "suggested_value" not in fields[key].get("description", {})
        with pytest.raises(vol.Invalid):
            schema({key: 0})
    assert schema(NORTH_FLAT)["model_source"] == "adaptive"
    for key, invalid in (
        ("panel_azimuth_deg", 361),
        ("panel_tilt_deg", -1),
        ("panel_azimuth_deg", False),
        ("panel_tilt_deg", ""),
    ):
        with pytest.raises(vol.Invalid):
            schema({**NORTH_FLAT, key: invalid})


def _meter_field(step):
    fields = _form(step)
    assert INFLUX not in fields
    assert "auto_geometry" not in fields
    return fields[PRODUCTION]


async def _run(path, exercise, *args):
    hass = core.HomeAssistant(str(path))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    entries = hass.config_entries = config_entries.ConfigEntries(hass, {})
    try:
        await loader.async_get_custom_components(hass)
        assert await bootstrap.async_load_base_functionality(hass)
        await hass.config.async_set_time_zone("Europe/Vienna")
        await hass.async_start()
        with patch(
            "custom_components.pv_forecast_planner.settings.get_instance",
            return_value=SimpleNamespace(recording=True, entity_filter=None),
        ):
            await exercise(hass, entries, *args)
    finally:
        await hass.async_stop(force=True)


async def _influx_flow(hass, entries, version):
    """Only store a supported HA entry ID. Never ask for a database connection."""
    from custom_components.pv_forecast_planner.settings import settings

    def database(api):
        return SimpleNamespace(
            domain="influxdb",
            entry_id=f"database-{api}",
            state=config_entries.ConfigEntryState.LOADED,
            title="private title",
            data={"api_version": api, "host": "database.invalid"},
            runtime_data=SimpleNamespace(event_to_json=lambda event: None),
        )

    db = database(version)
    loaded = [db, database("3")]
    original = entries.async_loaded_entries

    async def options():
        start = await entries.options.async_init(entry.entry_id)
        return await entries.options.async_configure(
            start["flow_id"], {"next_step_id": "forecast"}
        )

    with (
        patch.object(
            config_entries.ConfigEntries,
            "async_loaded_entries",
            side_effect=lambda domain: (
                loaded if domain == "influxdb" else original(domain)
            ),
        ),
        patch.object(config_entries.ConfigEntries, "async_setup", return_value=True),
    ):
        flows = entries.flow
        initial = await flows.async_init(DOMAIN, context={"source": "user"})
        fid = initial["flow_id"]
        _check_angles(initial)
        _meter_field(await flows.async_configure(fid, NORTH_FLAT))
        forecast = await flows.async_configure(fid, {PEAK: 6000})
        field = _form(forecast)[INFLUX]
        assert not field.get("required") and field["default"] == "@recorder"
        selector = field["selector"]["select"]
        assert selector["mode"] == "dropdown"
        assert selector["options"] == [
            {"value": "@recorder", "label": "Home Assistant Recorder"},
            {"value": db.entry_id, "label": f"InfluxDB {version}.x"},
        ]
        assert forecast["data_schema"]({})[INFLUX] == "@recorder"
        assert forecast["data_schema"]({INFLUX: "@recorder"})[INFLUX] == "@recorder"
        with pytest.raises(vol.Invalid):
            forecast["data_schema"]({INFLUX: "database-3"})
        result = await flows.async_configure(fid, {INFLUX: db.entry_id})
        entry = result["result"]
        assert entry.data[INFLUX] == db.entry_id
        assert "database.invalid" not in str(entry.data)

        sub = await entries.subentries.async_init(
            (entry.entry_id, "array"), context={"source": "user"}
        )
        _check_angles(sub)
        sub_model = await entries.subentries.async_configure(
            sub["flow_id"], {"array_name": "East", **EAST}
        )
        _meter_field(sub_model)
        await entries.subentries.async_configure(sub["flow_id"], {PEAK: 3000})
        assert INFLUX not in next(iter(entry.subentries.values())).data

        # A temporary outage must still allow users to keep or clear the source.
        loaded.remove(db)
        offline = await options()
        field = _form(offline)[INFLUX]
        assert field["description"]["suggested_value"] == db.entry_id
        assert (
            field["selector"]["select"]["options"][-1]["label"] == "InfluxDB (offline)"
        )
        await entries.options.async_configure(
            offline["flow_id"], {INFLUX: db.entry_id, "refresh_hours": 6}
        )
        assert settings(entry)[INFLUX] == db.entry_id
        clear = await options()
        await entries.options.async_configure(clear["flow_id"], {INFLUX: "@recorder"})
        assert settings(entry)[INFLUX] == ""
        hidden = await options()
        assert INFLUX not in _form(hidden)
        entries.options.async_abort(hidden["flow_id"])

        # Existing PV sites can opt in later, including sites without a sensor yet.
        loaded.append(db)
        choose = await options()
        loaded.remove(db)
        race = await entries.options.async_configure(
            choose["flow_id"], {INFLUX: db.entry_id}
        )
        assert race["errors"] == {"base": "influx_unavailable"}
        assert INFLUX not in _form(race)
        entries.options.async_abort(race["flow_id"])
        loaded.append(db)
        choose = await options()
        await entries.options.async_configure(choose["flow_id"], {INFLUX: db.entry_id})
        assert settings(entry)[INFLUX] == db.entry_id
        saved = await options()
        assert _form(saved)[INFLUX]["description"]["suggested_value"] == db.entry_id
        await entries.options.async_configure(saved["flow_id"], {})
        assert settings(entry)[INFLUX] == ""


async def _exercise(hass, entries):
    from custom_components.pv_forecast_planner.settings import settings

    registry = er.async_get(hass)
    own = registry.async_get_or_create("sensor", DOMAIN, "power")
    for entity, unit in [
        ("sensor.roof", "kW"),
        ("sensor.carport", "W"),
        ("sensor.energy", "kWh"),
        ("sensor.other", "W"),
        ("input_number.power", "W"),
        (own.entity_id, "W"),
    ]:
        hass.states.async_set(
            entity, "0", {"unit_of_measurement": unit, "state_class": "measurement"}
        )

    flows = entries.flow
    initial = await flows.async_init(DOMAIN, context={"source": "user"})
    _check_angles(initial)
    fid = initial["flow_id"]
    model = await flows.async_configure(fid, {"array_name": "Roof", **NORTH_FLAT})
    assert model["step_id"] == "model"
    sensor = _meter_field(model)
    assert sensor["selector"]["entity"]["filter"] == [
        {"domain": ["sensor"], "unit_of_measurement": ["W", "kW"]}
    ]
    for data in ({}, {PEAK: 0}, {PEAK: 7000, "inverter_limit_w": -50}):
        with pytest.raises(vol.Invalid):
            model["data_schema"](data)

    with patch(
        "custom_components.pv_forecast_planner.config_flow.validate_model",
        side_effect=AssertionError("Adaptive mode should not open a model file"),
    ):
        for eid in (
            "input_number.power",
            "sensor.missing",
            "sensor.energy",
            own.entity_id,
        ):
            bad = await flows.async_configure(fid, {PEAK: 7000, PRODUCTION: eid})
            assert bad["errors"] == {PRODUCTION: "invalid_production"}
        valid = await flows.async_configure(
            fid,
            {
                PEAK: 7000,
                "inverter_limit_w": 6000,
                PRODUCTION: "sensor.roof",
            },
        )
        assert valid["step_id"] == "forecast"
        assert INFLUX not in _form(valid)
        # Do not fetch weather or start the coordinator.
        with patch.object(
            config_entries.ConfigEntries, "async_setup", return_value=True
        ):
            result = await flows.async_configure(fid, {})
    entry = result["result"]
    assert entry.data["model_dir"] == "@adaptive"
    assert entry.data[PEAK] == 7000 and entry.data["inverter_limit_w"] == 6000
    assert NORTH_FLAT.items() <= entry.data.items()
    assert "auto_geometry" not in entry.data
    assert entry.data[PRODUCTION] == "sensor.roof"
    assert "model_source" not in entry.data

    for language in ("de", "en"):
        for section in ("config", "options"):
            labels = await translation.async_get_translations(
                hass, language, section, [DOMAIN]
            )
            assert any(k.endswith(f".step.forecast.data.{INFLUX}") for k in labels)
            assert any(k.endswith(".error.influx_unavailable") for k in labels)

    arrays = entries.subentries

    async def array_model(name=None, **context):
        start = await arrays.async_init(
            (entry.entry_id, "array"), context={"source": "user", **context}
        )
        _check_angles(start, None if name else EAST)
        return await arrays.async_configure(
            start["flow_id"], {"array_name": name, **EAST} if name else {}
        )

    async def site_model(**kwargs):
        opts = await entries.options.async_init(entry.entry_id)
        sid = opts["flow_id"]
        step = await entries.options.async_configure(sid, {"next_step_id": "site"})
        _check_angles(step, NORTH_FLAT)
        return await entries.options.async_configure(sid, kwargs)

    # The primary sensor must not pass into the new subentry.
    model = await array_model("Carport")
    assert not _meter_field(model).get("description", {}).get("suggested_value")
    car_id = model["flow_id"]
    bad = await arrays.async_configure(car_id, {PEAK: 5000, PRODUCTION: "sensor.roof"})
    assert bad["errors"] == {PRODUCTION: "duplicate_production"}

    pending = await array_model("Patio")
    await arrays.async_configure(car_id, {PEAK: 5000, PRODUCTION: "sensor.carport"})
    (car,) = entry.subentries.values()
    assert car.data["model_dir"] == "@adaptive"
    assert car.data["inverter_limit_w"] == 0
    assert EAST.items() <= car.data.items()
    assert "auto_geometry" not in car.data
    assert car.data[PRODUCTION] == "sensor.carport"
    pid = pending["flow_id"]
    bad = await arrays.async_configure(pid, {PEAK: 2500, PRODUCTION: "sensor.carport"})
    assert bad["errors"] == {PRODUCTION: "duplicate_production"}
    await arrays.async_configure(pid, {PEAK: 2500})
    patio = next(item for item in entry.subentries.values() if item.title == "Patio")
    assert PRODUCTION not in patio.data

    site = await site_model()
    assert _meter_field(site)["description"]["suggested_value"] == "sensor.roof"
    sid = site["flow_id"]
    bad = await entries.options.async_configure(sid, {PRODUCTION: "sensor.carport"})
    assert bad["errors"] == {PRODUCTION: "duplicate_production"}
    await entries.options.async_configure(sid, {})
    assert not settings(entry).get(PRODUCTION)

    # Switching to the existing model still supports a meter for scoring.
    site = await site_model(model_source="example")
    assert not _meter_field(site).get("description", {}).get("suggested_value")
    await entries.options.async_configure(site["flow_id"], {PRODUCTION: "sensor.other"})
    assert settings(entry)["model_dir"] == "@bundled"
    assert settings(entry)[PRODUCTION] == "sensor.other"
    assert "auto_geometry" not in settings(entry)
    assert NORTH_FLAT.items() <= settings(entry).items()
    assert not settings(entry).get("inverter_limit_w")

    sub = await array_model(source="reconfigure", subentry_id=car.subentry_id)
    assert _meter_field(sub)["description"]["suggested_value"] == "sensor.carport"
    await arrays.async_configure(sub["flow_id"], {})
    assert PRODUCTION not in entry.subentries[car.subentry_id].data
    assert EAST.items() <= entry.subentries[car.subentry_id].data.items()


def _check_plane(model, values=None):
    """New arrays never inherit a second face. Existing 0° values are visible."""
    group = _form(model)[PLANE]
    assert group["type"] == "expandable"
    assert group["expanded"] == bool(values)
    assert {f["name"] for f in group["schema"]} == FLAT.keys()
    for field in group["schema"]:
        assert "default" not in field
        expected = (values or {}).get(field["name"])
        assert field.get("description", {}).get("suggested_value") == expected


async def _planes(hass, entries):
    from custom_components.pv_forecast_planner.arrays import site_arrays
    from custom_components.pv_forecast_planner.learning import Learning
    from custom_components.pv_forecast_planner.settings import settings

    for language in ("de", "en"):
        for category in ("config", "options", "config_subentries"):
            labels = await translation.async_get_translations(
                hass, language, category, [DOMAIN]
            )
            for field in FLAT:
                assert any(
                    key.endswith(f".step.model.sections.{PLANE}.data.{field}")
                    for key in labels
                )
            assert any(".step.statistics.menu_options.keep_sensor" in k for k in labels)

    flow = entries.flow
    fid = (await flow.async_init(DOMAIN, context={"source": "user"}))["flow_id"]
    model = await flow.async_configure(fid, EAST)
    _check_plane(model)
    for field, invalid in (
        ("second_peak_w", -300),
        ("second_peak_w", 0.5),
        ("second_peak_w", 0),
        ("second_azimuth_deg", False),
        ("second_azimuth_deg", 361),
        ("second_tilt_deg", -1),
        ("second_tilt_deg", float("nan")),
        ("second_tilt_deg", 91),
    ):
        with pytest.raises(vol.Invalid):
            model["data_schema"]({PEAK: 10000, PLANE: {**FLAT, field: invalid}})
    for field in FLAT:
        partial = {k: v for k, v in FLAT.items() if k != field}
        model = await flow.async_configure(fid, {PEAK: 10000, PLANE: partial})
        assert model["errors"] == {"base": "incomplete_second_plane"}
        _check_plane(model, partial)
    for peak in [3500, 4000]:
        model = await flow.async_configure(fid, {PEAK: peak, PLANE: FLAT})
        assert model["errors"] == {"base": "invalid_second_peak"}
        _check_plane(model, FLAT)

    done = await flow.async_configure(
        fid, {PEAK: 10000, "inverter_limit_w": 7000, PLANE: FLAT}
    )
    assert done["step_id"] == "forecast"
    with patch.object(config_entries.ConfigEntries, "async_setup", return_value=True):
        entry = (await flow.async_configure(fid, {}))["result"]
    assert entry.data[PEAK] == 10000 and entry.data["inverter_limit_w"] == 7000
    assert PLANE not in entry.data and FLAT.items() <= entry.data.items()

    subs = entries.subentries
    extra = await subs.async_init((entry.entry_id, "array"), context={"source": "user"})
    sid = extra["flow_id"]
    model = await subs.async_configure(sid, {"array_name": "Garage", **EAST})
    _check_plane(model)
    await subs.async_configure(sid, {PEAK: 3000, PLANE: WEST})
    (sub,) = entry.subentries.values()
    assert WEST.items() <= sub.data.items()
    assert FLAT.items() <= settings(entry).items()
    cfg = settings(entry)
    learning = Learning(hass, entry, site_arrays(entry, cfg), cfg)
    assert learning.metadata("primary")["learning_planes"] == [
        [6000, 96.5, 12],
        [4000, 0, 0],
    ]
    assert learning.plants["primary"].limit == 7000
    assert learning.metadata(sub.subentry_id)["learning_planes"] == [
        [1000, 96.5, 12],
        [2000, 270.5, 28.5],
    ]

    extra = await subs.async_init(
        (entry.entry_id, "array"),
        context={"source": "reconfigure", "subentry_id": sub.subentry_id},
    )
    sid = extra["flow_id"]
    model = await subs.async_configure(sid, {})
    _check_plane(model, WEST)
    await subs.async_configure(sid, {PLANE: {}})
    assert not WEST.keys() & entry.subentries[sub.subentry_id].data.keys()

    async def options(**fields):
        oid = (await entries.options.async_init(entry.entry_id))["flow_id"]
        await entries.options.async_configure(oid, {"next_step_id": "site"})
        return await entries.options.async_configure(oid, fields)

    model = await options()
    _check_plane(model, FLAT)
    await entries.options.async_configure(model["flow_id"], {PLANE: {}})
    assert not settings(entry)["second_peak_w"]
    assert settings(entry)["second_azimuth_deg"] is None
    model = await options()
    _check_plane(model)
    await entries.options.async_configure(model["flow_id"], {PLANE: WEST})
    assert WEST.items() <= settings(entry).items()
    model = await options(model_source="example")
    assert PLANE not in _form(model)
    await entries.options.async_configure(model["flow_id"], {})
    assert not settings(entry)["second_peak_w"]
    model = await options(model_source="adaptive")
    _check_plane(model)
    entries.options.async_abort(model["flow_id"])


async def _warning(hass, entries):
    """A missing statistic should allow changing or deliberately keeping the meter."""
    from custom_components.pv_forecast_planner.settings import (
        production_statistics_missing,
    )

    meter = "sensor.roof"
    attrs = {"unit_of_measurement": "W"}
    hass.states.async_set(meter, "0", attrs)
    assert production_statistics_missing(hass, meter)
    flow = entries.flow
    fid = (await flow.async_init(DOMAIN, context={"source": "user"}))["flow_id"]
    await flow.async_configure(fid, EAST)
    data = {PEAK: 6000, PRODUCTION: meter, PLANE: WEST}
    warning = await flow.async_configure(fid, data)
    assert warning["step_id"] == "statistics"
    assert warning["menu_options"] == ["model", "keep_sensor"]
    assert warning["description_placeholders"] == {"entity_id": meter}
    model = await flow.async_configure(fid, {"next_step_id": "model"})
    _check_plane(model, WEST)
    assert _meter_field(model)["description"]["suggested_value"] == meter
    assert _form(model)[PEAK]["description"]["suggested_value"] == 6000
    await flow.async_configure(fid, data)
    forecast = await flow.async_configure(fid, {"next_step_id": "keep_sensor"})
    assert forecast["step_id"] == "forecast"
    with patch.object(config_entries.ConfigEntries, "async_setup", return_value=True):
        entry = (await flow.async_configure(fid, {}))["result"]
    assert entry.data[PRODUCTION] == meter
    assert WEST.items() <= entry.data.items()

    hass.states.async_set(meter, "0", {**attrs, "state_class": "measurement"})
    assert not production_statistics_missing(hass, meter)
    with patch(
        "custom_components.pv_forecast_planner.settings.get_instance"
    ) as instance:
        instance.return_value = SimpleNamespace(
            recording=True, entity_filter=lambda _: False
        )
        assert production_statistics_missing(hass, meter)
        instance.return_value = SimpleNamespace(recording=False, entity_filter=None)
        assert production_statistics_missing(hass, meter)
        instance.side_effect = KeyError
        assert production_statistics_missing(hass, meter)
    offline = er.async_get(hass).async_get_or_create(
        "sensor",
        "demo",
        "inverter",
        capabilities={"state_class": "measurement"},
        unit_of_measurement="kW",
    )
    assert not production_statistics_missing(hass, offline.entity_id)

    async def sub_warning(name):
        sub = await entries.subentries.async_init(
            (entry.entry_id, "array"), context={"source": "user"}
        )
        sid = sub["flow_id"]
        await entries.subentries.async_configure(sid, {"array_name": name, **EAST})
        warning = await entries.subentries.async_configure(
            sid, {PEAK: 4000, PRODUCTION: "sensor.other"}
        )
        assert warning["step_id"] == "statistics"
        return sid

    hass.states.async_set("sensor.other", "500", {**attrs, "state_class": "total"})
    first = await sub_warning("East")
    second = await sub_warning("South")
    keep = {"next_step_id": "keep_sensor"}
    await entries.subentries.async_configure(first, keep)
    retry = await entries.subentries.async_configure(second, keep)
    assert retry["errors"] == {PRODUCTION: "duplicate_production"}
    entries.subentries.async_abort(second)
