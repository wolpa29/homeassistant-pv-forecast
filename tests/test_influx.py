# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""PV Forecast uses its own InfluxDB options and only issues read queries."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.core import State

from custom_components.pv_forecast_planner import influx

SENSOR = "sensor.roof_power"
START = datetime(2025, 10, 26, 0, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)
DAY = timedelta(days=1)


def _fixture(version="1", unit="W"):
    state = State(SENSOR, "unavailable", {"unit_of_measurement": unit})
    hass = SimpleNamespace(
        states=SimpleNamespace(get=Mock(return_value=state)),
        async_add_executor_job=asyncio.to_thread,
    )
    config = {"url": "https://database.invalid:8086", "api_version": version}
    if version == "1":
        config.update(
            database="home_assistant", username="reader", password="fake-private"
        )
    else:
        config.update(org="Demo", bucket="Home Assistant", token="fake-private")
    return hass, config


def _read(hass, config, start=START, end=START + 12 * STEP):
    return asyncio.run(influx.async_read_influx(hass, config, SENSOR, start, end))


def _point(t, watts):
    return (t.isoformat(), watts)


def test_influxql_closed_utc_intervals_and_gaps():
    hass, config = _fixture(unit="kW")
    zone = ZoneInfo("Europe/Vienna")
    with patch.object(influx, "_query") as query:
        query.return_value = [
            _point(START - STEP, 2),
            _point(START, 2.25),
            _point(START + STEP, 0),
            _point(START + 3 * STEP, None),
            _point(START + 4 * STEP, float("nan")),
            _point(START + 5 * STEP, True),
            _point(START + 6 * STEP, -1),
            _point(START + STEP / 2, 1.5),
            _point(START + 12 * STEP, 3.5),
        ]
        assert _read(
            hass, config, START.astimezone(zone), (START + 12 * STEP).astimezone(zone)
        ) == {START: 2250.0, START + STEP: 0.0}
        _, connection, sql = query.await_args.args
        assert connection == config
        assert sql.startswith('SELECT mean("value") AS "watts" FROM "kW"')
        assert "\"entity_id\" = 'roof_power'" in sql
        assert "\"domain\" = 'sensor'" in sql
        assert "time >= '2025-10-26T00:00:00Z' AND time < '2025-10-26T01:00:00Z'" in sql
        assert sql.endswith("GROUP BY time(5m) fill(none) LIMIT 12")


@pytest.mark.parametrize("as_tag", [True, False])
def test_flux_export_overrides_and_units(as_tag):
    hass, config = _fixture(version="2")
    config.update(
        measurement="sensor__power",
        unit_column="unit_of_measurement" if as_tag else "unit_of_measurement_str",
    )
    with patch.object(influx, "_query") as read:
        read.return_value = [_point(START, 1000), _point(START + 2 * STEP, 1350.5)]
        assert _read(hass, config) == {START: 1000, START + 2 * STEP: 1350.5}
        query = read.await_args.args[-1]
        assert query.startswith(
            'from(bucket: "Home Assistant") |> range(start: 2025-10-26T00:00:00Z, stop: 2025-10-26T01:00:00Z)'
        )
        assert 'r._measurement == "sensor__power"' in query
        assert 'r.entity_id == "roof_power"' in query
        assert 'timeSrc: "_start"' in query and "createEmpty: false" in query
        assert (
            'r.unit_of_measurement == "W"' in query
            if as_tag
            else 'r.unit_of_measurement_str == "W"' in query and "pivot(" in query
        )
        assert "fake-private" not in query


def test_completed_windows_and_bounded_requests():
    hass, config = _fixture()
    with patch.object(influx, "_query") as query:
        query.side_effect = [
            [_point(START, 120)],
            [_point(START + 14 * DAY, 170)],
        ]
        assert _read(hass, config, end=START + 14 * DAY + STEP) == {
            START: 120,
            START + 14 * DAY: 170,
        }
        first, second = (call.args[-1] for call in query.await_args_list)
        assert first.endswith("LIMIT 4032")
        assert second.endswith("LIMIT 1")
        assert "time < '2025-11-09T00:00:00Z'" in first
        assert "time >= '2025-11-09T00:00:00Z'" in second
        query.side_effect = None
        query.return_value = [
            _point(START, 123),
            _point(START + STEP, 34),
            _point(START + 2 * STEP, 56),
        ]
        with patch.object(influx.dt_util, "utcnow", return_value=START + 2.5 * STEP):
            assert _read(hass, config, start=START + STEP / 2) == {START + STEP: 34}
            assert query.await_args.args[-1].endswith("LIMIT 1")


def test_no_query_for_unknown_source_sensor_unit_or_interval():
    hass, config = _fixture()
    with patch.object(influx, "_query") as query:
        for missing in (None, {}, "legacy-entry-id"):
            assert not _read(hass, missing)
        assert not _read(hass, config, end=START + 368 * DAY)
        assert not _read(hass, config, end=START + STEP / 2)
        assert not _read(hass, config, start=START.replace(tzinfo=None))
        assert not _read(hass, dict(config, measurement="kW"))
        hass.states.get.return_value = State(
            SENSOR, "12", {"unit_of_measurement": "kWh"}
        )
        assert not _read(hass, config)
        hass.states.get.return_value = None
        assert not _read(hass, config)
        query.assert_not_awaited()


@pytest.mark.parametrize(
    ("version", "changes"),
    [
        ("1", {"url": "https://user:pass@db.local"}),
        ("2", {"url": "file:///local"}),
        ("2", {"url": "https://db.local?debug=true"}),
        ("2", {"url": "https://db.local/#bad"}),
        ("2", {"url": "https://db.local:99999"}),
        ("1", {"url": "https://db.local\n"}),
        ("1", {"username": "name:password"}),
        ("1", {"password": ""}),
        ("1", {"api_version": "3"}),
        ("1", {"measurement": 'W"; DROP MEASUREMENT "W'}),
        ("2", {"unit_column": "other_column"}),
        ("2", {"measurement": "$" + "{other}"}),
        ("2", {"bucket": 'bad") |> to(bucket: "other'}),
        ("2", {"token": "token\r\nheader"}),
    ],
)
def test_invalid_settings_rejected_before_connection(version, changes):
    hass, config = _fixture(version)
    config.update(changes)
    with patch.object(influx, "_query") as query:
        assert asyncio.run(influx.async_validate_influx(hass, config)) == (
            "invalid_url" if "url" in changes else "invalid_influx"
        )
        assert not _read(hass, config)
        query.assert_not_awaited()


def test_partial_results_and_duplicates_are_not_used(caplog):
    hass, config = _fixture()
    caplog.set_level("DEBUG", logger=influx.__name__)
    with patch.object(influx, "_query") as query:
        query.side_effect = [
            [_point(START, 100)],
            TimeoutError("private URL fake-private"),
        ]
        assert not _read(hass, config, end=START + 15 * DAY)
        assert "fake-private" not in caplog.text
        assert "Recorder" in caplog.text
        query.side_effect = None
        query.return_value = [_point(START, 1), _point(START, 2)]
        assert not _read(hass, config)


def test_flux_large_range_skips_empty_months_and_duplicate_tags():
    hass, config = _fixture(version="2")
    with patch.object(influx, "_query") as read:
        read.side_effect = [
            [_point(START + STEP / 2, None), _point(START + STEP * 2, None)],
            [_point(START, 500), _point(START, 500), _point(START + 2 * STEP, 100)],
        ]
        assert _read(hass, config, start=START - 360 * DAY, end=START + 6 * DAY) == {
            START: 500,
            START + 2 * STEP: 100,
        }
        probe, query = [call.args[-1] for call in read.await_args_list]
        assert "first()" in probe and "last()" in probe
        assert 'unique(column: "_time")' in query
        assert "range(start: 2025-10-26T00:00:00Z, stop: 2025-10-26T00:15:00Z)" in query
        assert query.endswith("limit(n: 3)")


async def _exercise_server(version, handler):
    """Use a real aiohttp client against a loopback-only InfluxDB stand-in."""
    hass, config = _fixture(version, unit="kW")
    config.update(
        measurement="sensor.roof_power", unit_column="unit_of_measurement_str"
    )
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        config["url"] = str(server.make_url("/proxy/"))
        with patch.object(influx, "async_get_clientsession", return_value=session):
            validation = await influx.async_validate_influx(hass, config)
            values = await influx.async_read_influx(
                hass, config, SENSOR, START, START + 12 * STEP
            )
    return validation, values


@pytest.mark.parametrize("version", ["1", "2"])
def test_queries_are_read_only_using_separate_auth_headers(version):
    seen = []

    async def handler(request):
        body = (await request.post())["q"] if version == "1" else await request.text()
        seen.append(
            (request.method, request.path_qs, request.headers["Authorization"], body)
        )
        if version == "1":
            series = {"columns": ["time", "watts"], "values": [_point(START, 1.25)]}
            return web.json_response({"results": [{"series": [series]}]})
        header = (
            "#datatype,string,long,dateTime:RFC3339,double\n"
            "#group,false,false,false,false\n"
            "#default,_result,,,\n"
            ",result,table,_time,_value\n"
        )
        return web.Response(
            text=header
            + ",,0,2025-10-26T00:00:00Z,1.25\n\n"
            + header
            + ",,1,2025-10-26T00:05:00Z,0.5\n",
            content_type="text/csv",
        )

    expected = {START: 1250.0}
    if version == "2":
        expected[START + STEP] = 500.0
    assert asyncio.run(_exercise_server(version, handler)) == (None, expected)
    assert len(seen) == 2
    for method, path, auth, body in seen:
        assert method == "POST"
        assert "fake-private" not in path + body
        if version == "1":
            assert path == "/proxy/query?db=home_assistant"
            assert auth == aiohttp.encode_basic_auth("reader", "fake-private")
            assert body.startswith(
                'SELECT mean("value") AS "watts" FROM "sensor.roof_power"'
            )
        else:
            assert path == "/proxy/api/v2/query?org=Demo"
            assert auth == "Token fake-private"
            assert body.startswith('from(bucket: "Home Assistant")')
            assert "to(" not in body
    if version == "1":
        assert "\"unit_of_measurement_str\" = 'kW'" in seen[1][-1]
    else:
        # Dropping _value first avoids schema collisions across mixed types.
        assert 'keep(columns: ["_time"]) |> group()' in seen[0][-1]
        assert 'r._measurement == "sensor.roof_power"' in seen[1][-1]


@pytest.mark.parametrize(
    ("version", "status", "body", "error"),
    [
        ("1", 401, b"fake-private", "invalid_auth"),
        ("2", 403, b"fake-private", "invalid_auth"),
        ("1", 307, b"", "cannot_connect"),
        ("2", 500, b"", "cannot_connect"),
        ("1", 200, b'{"results":[{"error":"fake-private"}]}', "cannot_connect"),
        ("1", 200, b'{"results":[{"partial":true}]}', "cannot_connect"),
        ("2", 200, b",error,reference\n,fake-private,0", "cannot_connect"),
        ("2", 200, b"<html>Login</html>", "cannot_connect"),
        ("2", 200, b"oversized", "cannot_connect"),
    ],
)
def test_http_failures_fall_back_without_redirects_or_secret_logs(
    version, status, body, error, caplog
):
    paths = []

    async def handler(request):
        paths.append(request.path)
        headers = {"Location": "/other"} if status == 307 else {}
        data = b" " * (influx._MAX_BYTES + 1) if body == b"oversized" else body
        return web.Response(status=status, headers=headers, body=data)

    assert asyncio.run(_exercise_server(version, handler)) == (error, {})
    assert len(paths) == 2 and "/other" not in paths
    assert "fake-private" not in caplog.text
