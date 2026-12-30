# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Fair forward comparisons, local calendar boundaries and entity permissions."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api

from custom_components.pv_forecast_planner import history as h
from custom_components.pv_forecast_planner.const import DOMAIN
from custom_components.pv_forecast_planner.pv.forecast import PvForecastPoint
from custom_components.pv_forecast_planner.timeline import from_points

SITE = {"latitude": 48.2, "longitude": 16.37}
ZONE = ZoneInfo("Europe/Vienna")
MIDNIGHT = datetime(2026, 12, 12, tzinfo=ZONE)
HOUR = timedelta(hours=1)
DAY = 24 * HOUR


def _curve(issued, watts=1000, hours=48, constant=False):
    issued = issued.astimezone(UTC)
    points = []
    for i in range(4 * hours):
        stamp = issued + i * HOUR / 4
        value = watts if constant or stamp.astimezone(ZONE).hour == 12 else 0
        points.append(PvForecastPoint(stamp, value))
    return from_points(issued, tuple(points))


def _readings(day):
    t = day.astimezone(UTC)
    readings = {}
    while t < day + DAY:
        readings[t] = 800 if t.astimezone(ZONE).hour == 12 else 0
        t += HOUR
    return readings


def test_freeze_first_complete_before_dawn_and_day_ahead():
    archive = {}
    h.capture(archive, _curve(MIDNIGHT - DAY + 17 * HOUR, 700), ZONE, **SITE)
    h.capture(archive, _curve(MIDNIGHT + 5 * HOUR), ZONE, **SITE)
    saved = json.dumps(archive, allow_nan=False)
    h.capture(archive, _curve(MIDNIGHT + 6 * HOUR, 5000), ZONE, **SITE)
    assert json.dumps(archive) == saved
    archive = json.loads(saved)
    actual = _readings(MIDNIGHT)
    assert not h.history(archive, actual, ZONE, MIDNIGHT + DAY - HOUR)
    rows = h.history(archive, actual, ZONE, MIDNIGHT + DAY)
    assert len(rows) == 1
    row = rows[0]
    assert row["date"] == "2026-12-12"
    assert row["today_kwh"] == 1
    assert row["tomorrow_kwh"] == 0.7
    assert row["actual_kwh"] == 0.8
    for series, expected in (("today", 1000), ("tomorrow", 700), ("actual", 800)):
        assert len(row[series]) == 24
        assert row[series][12] == expected
    assert row["today"][2] is None
    row["today"][12] = 123
    assert json.dumps(archive) == saved


def test_no_backfill_no_invented_zeroes():
    archive = {}
    h.capture(archive, _curve(MIDNIGHT, hours=13), ZONE, **SITE)
    curve = _curve(MIDNIGHT)
    gap = curve.forecast_points[:47] + curve.forecast_points[48:]
    h.capture(archive, replace(curve, forecast_points=gap), ZONE, **SITE)
    assert not archive
    h.capture(archive, _curve(MIDNIGHT + 10 * HOUR), ZONE, **SITE)
    assert list(archive) == ["2026-12-13"]
    measurements = _readings(MIDNIGHT + DAY)
    (row,) = h.history(archive, measurements, ZONE, MIDNIGHT + 2 * DAY)
    assert row["today"] == [None] * 24 and row["today_kwh"] is None
    assert row["tomorrow_kwh"] == 1
    h.capture(archive, _curve(MIDNIGHT + 62 * DAY), ZONE, **SITE)
    assert "2026-12-13" not in archive


@pytest.mark.parametrize(
    "hour, value", [(12, None), (11, -1), (12, True), (12, float("nan")), (1, 1500)]
)
def test_bad_production(hour, value):
    archive = {}
    h.capture(archive, _curve(MIDNIGHT), ZONE, **SITE)
    data = _readings(MIDNIGHT)
    data[MIDNIGHT.astimezone(UTC) + HOUR * hour] = value
    assert not h.history(archive, data, ZONE, MIDNIGHT + DAY)


def test_missing_night_data_and_zero_yield():
    archive = {}
    h.capture(archive, _curve(MIDNIGHT, 0), ZONE, **SITE)
    data = dict.fromkeys(_readings(MIDNIGHT), 0)
    del data[MIDNIGHT.astimezone(UTC)]
    (row,) = h.history(archive, data, ZONE, MIDNIGHT + DAY)
    assert row["actual_kwh"] == row["today_kwh"] == 0
    assert row["actual"][0] is None
    assert row["actual"][12] == 0


@pytest.mark.parametrize("month, day, length", [(3, 29, 23), (10, 25, 25)])
def test_dst(month, day, length):
    start = datetime(2026, month, day, tzinfo=ZONE)
    archive = {}
    h.capture(archive, _curve(start, 10, constant=True), ZONE, **SITE)
    readings = dict.fromkeys(_readings(start), 10)
    if length == 25:
        readings[start.astimezone(UTC) + 2 * HOUR] = 5
        readings[start.astimezone(UTC) + 3 * HOUR] = 15
    (row,) = h.history(archive, readings, ZONE, start + DAY)
    assert row["today_kwh"] == row["actual_kwh"] == length * 0.01
    assert len(row["hours"]) == length
    assert len(row["actual"]) == len(row["today"]) == 24
    assert row["actual"][2] == (10 if length == 25 else None)


def test_combination_requires_same_runs_and_all_arrays():
    def records(issued, previous):
        archive = {}
        h.capture(archive, _curve(MIDNIGHT - DAY + previous * HOUR), ZONE, **SITE)
        h.capture(archive, _curve(MIDNIGHT + issued * HOUR), ZONE, **SITE)
        return h.history(archive, _readings(MIDNIGHT), ZONE, MIDNIGHT + DAY)

    a = records(1, 13)
    b = records(2, 13)
    c = records(3, 14)
    assert not h.combine_history([])
    assert not h.combine_history([a, []])
    assert not h.combine_history([a, c])
    (row,) = h.combine_history([a, b])
    assert row["actual_kwh"] == 1.6
    assert row["today_kwh"] is None
    assert row["today"] == [None] * 24
    assert row["tomorrow_kwh"] == 2
    assert row["tomorrow"][12] == 2000


def test_websocket_permissions():
    site = SimpleNamespace(
        production={"primary": "sensor.roof", "a2": "sensor.carport"},
        histories={"primary": [1], "a2": [2], "total": [3]},
    )
    entry = SimpleNamespace(entry_id="abc", runtime_data=site)
    hass = SimpleNamespace(data={}, config_entries=MagicMock())
    hass.config_entries.async_loaded_entries.return_value = [entry]
    h.async_register_history(hass)
    command, schema = hass.data["websocket_api"][f"{DOMAIN}/history"]
    msg = schema({"type": f"{DOMAIN}/history", "entity_id": "sensor.pv", "id": 4})
    entity = SimpleNamespace(
        unique_id="abc_forecast_power",
        platform=DOMAIN,
        config_entry_id="abc",
        config_subentry_id=None,
        disabled_by=None,
    )

    def request(*denied):
        conn = MagicMock()
        conn.user.permissions.check_entity.side_effect = lambda name, policy: (
            policy == POLICY_READ and name not in denied
        )
        with patch.object(h.er, "async_get") as registry:
            registry.return_value.async_get.return_value = entity
            command(hass, conn, msg)
        return conn

    request().send_result.assert_called_once_with(4, {"days": [3]})
    for private in ("sensor.pv", "sensor.roof", "sensor.carport"):
        denied = request(private)
        denied.send_result.assert_not_called()
        assert denied.send_error.call_args.args[1] == websocket_api.ERR_UNAUTHORIZED
    entity.unique_id = "abc_primary_forecast_power"
    request("sensor.carport").send_result.assert_called_once_with(4, {"days": [1]})
    entity.unique_id = "abc_a2_forecast_power"
    entity.config_subentry_id = "a2"
    request("sensor.roof").send_result.assert_called_once_with(4, {"days": [2]})
    request("sensor.carport").send_result.assert_not_called()
    entity.unique_id = "abc_a2_safe_forecast_power"
    assert request().send_error.call_args.args[1] == websocket_api.ERR_NOT_FOUND
    entity.unique_id = "abc_a2_forecast_power"
    site.production["a2"] = ""
    request().send_result.assert_called_once_with(4, {"days": []})
    entity.platform = "other"
    assert request().send_error.call_args.args[1] == websocket_api.ERR_NOT_FOUND


def test_sleeping_inverter_and_production_at_twilight():
    for start, hour in ((MIDNIGHT, 16), (MIDNIGHT.replace(month=9, day=10), 19)):
        archive = {}
        h.capture(archive, _curve(start), ZONE, **SITE)
        actual = _readings(start)
        stamp = start.astimezone(UTC) + HOUR * hour
        del actual[stamp]
        assert h.history(archive, actual, ZONE, start + DAY)
        actual[stamp] = 80
        (row,) = h.history(archive, actual, ZONE, start + DAY)
        assert row["actual_kwh"] == pytest.approx(0.88)
        del actual[start.astimezone(UTC) + HOUR * 12]
        assert not h.history(archive, actual, ZONE, start + DAY)
