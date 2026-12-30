# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Private learning state must follow the correct meter across reconfiguration."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from custom_components.pv_forecast_planner import learning, resolution
from custom_components.pv_forecast_planner.arrays import site_arrays
from custom_components.pv_forecast_planner.pv.adaptive import train
from custom_components.pv_forecast_planner.pv.forecast import PvForecastPoint
from custom_components.pv_forecast_planner.timeline import STEP, from_points

SITE = {
    "model_dir": "@adaptive",
    "system_peak_w": 5000,
    "panel_azimuth_deg": 180,
    "panel_tilt_deg": 35,
    "forecast_days": 2,
    "latitude": 48,
    "longitude": 16,
    "timezone": "UTC",
    "secondary_forecast_model": "icon_eu",
    "production_entity": "sensor.inverter",
    "inverter_limit_w": 4000,
}
SOURCE = {
    "api_version": "2",
    "url": "https://db.invalid",
    "org": "test",
    "bucket": "one",
    "token": "test-token",
}
NOW = datetime(2026, 6, 13, tzinfo=UTC)
HOUR = timedelta(hours=1)
WX = (600, 550, 100, 20, 20, 5, 0)


async def _executor(fn, *args):
    return fn(*args)


def _make(cfg=SITE, sub=None):
    cfg = dict(cfg)
    options = {"influx": cfg.pop("influx")} if "influx" in cfg else {}
    entry = SimpleNamespace(entry_id="local", subentries={}, options=options)
    if sub:
        entry.subentries["b"] = SimpleNamespace(
            subentry_type="array", title="B", subentry_id="b", data=sub
        )
    with (
        patch.object(learning, "Store", side_effect=lambda *a, **kw: AsyncMock()),
        patch.object(resolution, "fine_store", return_value=AsyncMock()),
    ):
        target = learning.Learning(
            SimpleNamespace(async_add_executor_job=_executor),
            entry,
            site_arrays(entry, cfg),
            cfg,
        )
    target.zone = UTC
    return target


def test_history_identity_and_meter_isolation():
    target = _make(
        sub={
            "model_dir": "@adaptive",
            "system_peak_w": 1234,
            "panel_azimuth_deg": 0,
            "panel_tilt_deg": 0,
        }
    )
    assert target.production["b"] == ""
    assert target.plants["b"].limit == 0
    assert (
        target.metadata("b")["learning_azimuth"]
        == target.metadata("b")["learning_tilt"]
        == 0
    )
    assert target.metadata("total") == {}
    assert target.metadata("b")["learning_mode"] == "physical"
    updated = _make(SITE | {"forecast_days": 4})
    assert updated.keys["primary"] != target.keys["primary"]
    assert updated.history_keys["primary"] == target.history_keys["primary"]
    changed = _make(SITE | {"production_entity": "sensor.new"})
    assert changed.history_keys["primary"] != target.history_keys["primary"]


def test_monitor_rolling_history_and_no_weather_requests():
    target = _make(SITE | {"model_dir": "@bundled"})
    assert target.metadata("total")["learning_mode"] == "monitor"
    for i in range(63):
        now = NOW + i * 24 * HOUR
        curve = from_points(
            now, tuple(PvForecastPoint(now + STEP * j, 100) for j in range(192))
        )
        target.record("primary", curve)
        assert target._dirty
        target._dirty = False
        target.record("primary", curve)
        assert not target._dirty
    assert len(target.archive["primary"]) == 62
    with (
        patch.object(learning, "fetch_sources") as fetch,
        patch.object(learning, "async_read_power", return_value={}),
    ):
        asyncio.run(target.async_prepare_day(NOW, forecast=True))
        assert asyncio.run(target.async_forecasts(NOW)) == {}
        fetch.assert_not_called()


def test_site_history_freezes_first_joint_run_after_adding_array():
    zone = ZoneInfo("Europe/Vienna")
    midnight = NOW.astimezone(zone).replace(hour=0).astimezone(UTC)
    cfg = SITE | {"timezone": zone.key}
    second = cfg | {"production_entity": "sensor.east", "panel_azimuth_deg": 90}

    def curve(issued, watts):
        points = []
        for i in range(192):
            stamp = issued + i * STEP
            value = watts if 10 <= stamp.hour < 14 else 0
            points.append(PvForecastPoint(stamp, value))
        return from_points(issued, tuple(points))

    def reload_site(previous):
        asyncio.run(previous.async_save())
        saved = deepcopy(previous.store.async_save.await_args.args[0])
        target = _make(cfg, second)
        target.store.async_load.return_value = saved
        target.weather_store.async_load.return_value = None
        target.fine.store.async_load.return_value = None
        asyncio.run(target.async_load(zone))
        return target

    first = _make(cfg)
    first.zone = zone
    roof = curve(midnight, 1000)
    first.record("primary", roof)
    site = reload_site(first)
    east = curve(midnight + HOUR, 500)
    site.record("b", east)
    site.record_site([roof])
    site.record_site([roof, east])
    almost = replace(curve(midnight, 500), generated_at=midnight + timedelta(seconds=1))
    site.record_site([roof, almost])
    assert not site.site_archive

    # Neither the two earlier individual runs nor a later revision may become
    # the site comparison. Only the first simultaneous pair qualifies.
    issued = midnight + 2 * HOUR
    for when, power in ((issued, (1200, 600)), (issued + STEP, (1600, 700))):
        curves = [curve(when, watts) for watts in power]
        for key, result in zip(("primary", "b"), curves, strict=True):
            site.record(key, result)
        site.record_site(curves)
    assert site.site_archive
    restored = reload_site(site)

    async def readings(_hass, entity, start, end):
        assert end == midnight + 24 * HOUR
        watts = {"sensor.inverter": 900, "sensor.east": 400}[entity]
        stamps = (midnight + i * HOUR for i in range(24))
        return {t: watts if 10 <= t.hour < 14 else 0 for t in stamps}

    with patch.object(learning, "async_read_power", side_effect=readings):
        asyncio.run(restored.async_prepare_day(midnight + 24 * HOUR, forecast=False))
    assert restored.histories["primary"][0]["today_kwh"] == 4
    assert restored.histories["b"][0]["today_kwh"] == 2
    (total,) = restored.histories["total"]
    assert total["date"] == midnight.astimezone(zone).date().isoformat()
    assert total["today_generated_at"] == issued.isoformat()
    assert total["today_kwh"] == 7.2
    assert total["actual_kwh"] == 5.2
    assert total["today"][12] == 1800 and total["actual"][12] == 1300


def test_no_recorder_does_not_break_physics():
    target = _make()
    wx = {"gfs_global": {NOW + i * HOUR: WX for i in range(48)}}
    with (
        patch.object(learning, "fetch_sources", return_value=wx) as fetch,
        patch.object(learning, "async_read_power", side_effect=RuntimeError),
    ):
        asyncio.run(target.async_prepare_day(NOW, forecast=True))
        result = asyncio.run(target.async_forecasts(NOW))
        assert result["primary"][1].total_energy_kwh > 1
        assert fetch.call_count == 1
        assert target.metadata("total")["learning_status"] == "no_data"


def test_retries_for_new_array_leave_established_array_alone():
    target = _make(
        sub={
            "production_entity": "sensor.new",
            "panel_azimuth_deg": 90,
            "panel_tilt_deg": 20,
            "model_dir": "@adaptive",
            "system_peak_w": 1234,
        }
    )
    power = {
        NOW - i * HOUR: 1000 if 8 <= (-i) % 24 <= 15 else 0
        for i in range(1, 24 * 18 + 1)
    }
    wx = {"icon_eu": dict.fromkeys(power, WX), "gfs_global": {NOW - HOUR: WX}}
    with (
        patch.object(learning, "async_read_power", side_effect=[power, {}, {}]) as read,
        patch.object(learning, "fetch_sources", return_value=wx) as fetch,
        patch.object(learning, "train", wraps=train) as fit,
    ):
        asyncio.run(target.async_prepare_day(NOW, forecast=True))
        asyncio.run(target.async_prepare_day(NOW + 4 * HOUR, forecast=False))
        asyncio.run(target.async_prepare_day(NOW + 5 * HOUR, forecast=True))
        assert fit.call_count == 2
        assert fetch.call_count == 1 and read.call_count == 3
        target.products = ["icon_eu"]
        assert target.metadata("primary")["learning_model"] == "blend"
        target.products = ["gfs_global"]
        assert target.metadata("primary")["learning_model"] == "physics"
        assert target.metadata("primary")["learning_status"] != "ready"


def test_private_cache_round_trip_and_sensor_replacement():
    target = _make()
    wx = {"icon_eu": {NOW: WX}}
    assert learning._deserialize(learning._serialize(wx)) == wx
    target.store.async_load.return_value = {
        "primary": {"key": "different", "archive": {"2026-01-01": {}}}
    }
    target.weather_store.async_load.return_value = {"site": "different", "rows": {}}
    asyncio.run(target.async_load(UTC))
    assert not target.archive["primary"]
    assert not target.weather
    target.store.async_save.assert_awaited_once()
    target.weather_store.async_remove.assert_awaited_once()


def test_old_angle_option_and_cached_angles_are_ignored():
    target = _make(SITE | {"auto_geometry": True})
    curve = from_points(NOW, (PvForecastPoint(NOW, 0),))
    target.restore(
        "primary",
        curve,
        {"learning_mode": "adaptive", "learning_azimuth": 20, "learning_tilt": 60},
    )
    meta = target.metadata("total")
    assert meta["learning_azimuth"] == SITE["panel_azimuth_deg"]
    assert meta["learning_tilt"] == SITE["panel_tilt_deg"]
    assert target.plants["primary"] == _make().plants["primary"]


def test_restore_influx_counts_belong_to_cached_forecast():
    cfg = SITE | {"influx": SOURCE}
    initial = _make(cfg)
    other = _make(SITE | {"influx": SOURCE | {"bucket": "two"}})
    assert initial.keys != other.keys
    assert initial.keys == _make(SITE | {"influx": SOURCE | {"token": "changed"}}).keys
    assert initial.history_keys == other.history_keys
    initial.fine.counts["primary"] = 123
    initial.fine.repaired["primary"] = 2
    initial.fine.shapes["primary"] = {10: (0.1, 0.0, 0.0, -0.1)}
    restored = _make(cfg)
    restored.restore(
        "primary",
        from_points(NOW, (PvForecastPoint(NOW, 0),)),
        initial.metadata("primary"),
    )
    info = restored.metadata("primary")
    assert info["learning_influx_hours"] == 123
    assert info["learning_influx_profile_hours"] == 1
    assert info["learning_influx_filled"] == 2


def test_upgrade_preserves_meter_comparisons_and_separates_new_fits():
    """0.8 histories survive reconfiguration. A different meter never inherits them."""
    second = SITE | {"production_entity": "sensor.east"}
    prev = _make(SITE, second)
    day = (NOW - 24 * HOUR).date().isoformat()
    snapshot = {day: {"today": {"kwh": 12}}}
    ledger = {
        day: {
            "0": {"start": 1000, "issued": 999, "values": [{"gfs_global/physics": 0.0}]}
        }
    }
    legacy = {
        key: {"key": value, "archive": snapshot, "ledger": ledger}
        for key, value in prev._legacy_keys.items()
    }
    legacy["total"] = {"key": learning.digest(prev._legacy_keys), "archive": snapshot}

    async def reload(records, cfg):
        value = _make(cfg, second)
        value.store.async_load.return_value = deepcopy(records)
        value.weather_store.async_load.return_value = None
        value.fine.store.async_load.return_value = None
        await value.async_load(UTC)
        return value, value.store.async_save.await_args.args[0]

    base, saved = asyncio.run(reload(legacy, SITE))
    assert base.site_archive == base.archive["primary"] == snapshot
    assert base.ledger["primary"] == ledger
    for changes in (
        {"panel_tilt_deg": 34},
        {"inverter_limit_w": 3500},
        {"system_peak_w": 5100},
        {"second_peak_w": 2000, "second_azimuth_deg": 90, "second_tilt_deg": 10},
        {"secondary_forecast_model": "gfs_global"},
    ):
        adjusted, _ = asyncio.run(reload(saved, SITE | changes))
        assert adjusted.archive["primary"] == adjusted.site_archive == snapshot
        assert adjusted.ledger["primary"] == {}
        assert adjusted.keys["primary"] != base.keys["primary"]
    new, switched = asyncio.run(
        reload(saved, SITE | {"production_entity": "sensor.new"})
    )
    assert not new.site_archive and not new.archive["primary"]
    assert new.archive["b"] == snapshot
    returned, _ = asyncio.run(reload(switched, SITE))
    assert returned.site_archive == returned.archive["primary"] == snapshot
    assert not returned.ledger["primary"]


def test_influx_repairs_survive_retry_and_refitting():
    target = _make(SITE | {"influx": SOURCE})
    key = "primary"
    target.fine.store.async_load.return_value = None
    asyncio.run(target.fine.async_load(target.plants, target.production))
    source = {NOW - HOUR + HOUR * i / 12: 80 for i in range(12)}
    weather = {model: {NOW - HOUR: WX} for model in target.models}
    with (
        patch.object(learning, "async_read_power", return_value={}),
        patch.object(resolution, "async_read_influx", return_value=source),
        patch.object(learning, "fetch_sources", return_value=weather),
        patch.object(learning, "train", wraps=train) as fit,
    ):
        asyncio.run(target.async_prepare_day(NOW, forecast=True))
        target.products = list(weather)
        for offset, forecast in ((3, False), (3, True), (6, False)):
            asyncio.run(
                target.async_prepare_day(NOW + offset * HOUR, forecast=forecast)
            )
            assert target.actual[key] == {NOW - HOUR: 80}
            assert target.recorded[key] == {}
            assert key in target._trained
            assert target.metadata(key)["learning_status"] == "warming_up"
            assert target.metadata(key)["production_statistics_missing"]
        assert fit.call_count == 1
        target._trained.clear()
        asyncio.run(target.async_prepare_day(NOW + 7 * HOUR, forecast=True))
        assert target.metadata(key)["learning_influx_filled"] == 1
        assert fit.call_count == 2


def test_partial_previous_weather_day_retries_after_six_hours():
    target = _make()
    first = NOW - 24 * HOUR
    partial = {s: {first: WX} for s in target.models}
    complete = {s: {first: WX, NOW - HOUR: WX} for s in target.models}
    with (
        patch.object(learning, "async_read_power", return_value={NOW - HOUR: 0}),
        patch.object(
            learning, "fetch_sources", side_effect=[partial, complete]
        ) as read,
    ):
        for offset in (0, 3, 6, 12):
            asyncio.run(target.async_prepare_day(NOW + offset * HOUR, forecast=True))
        assert read.call_count == 2
        assert target.weather == complete


def test_legacy_single_plane_configuration_fingerprints():
    """Frozen with the actual 0.8.0 implementation, before registry tracking."""
    # A legacy source reference no longer enables a database connection. The
    # historical meter keys keep both daily comparisons and model scores.
    target = _make(
        SITE | {"influx_entry_id": "one"}, SITE | {"production_entity": "sensor.port"}
    )
    assert not target.fine.source
    assert (
        target.legacy_curves
        == _make(SITE, SITE | {"production_entity": "sensor.port"}).legacy_curves
    )
    assert (
        target._legacy_keys["primary"]
        == "e9d8e9726a9731d29e1458027b1808219a7d9945bc749262dd4400e44be6014c"
    )
    assert (
        target._legacy_keys["b"]
        == "c840f18ce47476640b7ceb45c97fb2fecb3a457f4481a2c7be1ad888544af0c9"
    )
