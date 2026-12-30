# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Offline checks for HA's optional InfluxDB v1/v2 power history."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import State

from custom_components.pv_forecast_planner import influx

SENSOR = "sensor.roof_power"
START = datetime(2025, 10, 26, 0, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)
DAY = timedelta(days=1)


def _fixture(version="1", unit="W"):
    state = State(SENSOR, "unavailable", {"unit_of_measurement": unit})
    point = {
        "measurement": unit,
        "tags": {"domain": "sensor", "entity_id": "roof_power"},
        "fields": {"value": 0.0},
    }
    entry = SimpleNamespace(
        state=ConfigEntryState.LOADED,
        domain="influxdb",
        data={
            "api_version": version,
            "database": "home_assistant",
            "bucket": "Home Assistant",
            "token": "fake-private",
        },
        runtime_data=SimpleNamespace(event_to_json=Mock(return_value=point)),
    )
    hass = SimpleNamespace(
        states=SimpleNamespace(get=Mock(return_value=state)),
        config_entries=SimpleNamespace(async_get_entry=Mock(return_value=entry)),
        async_add_executor_job=asyncio.to_thread,
    )
    return hass, entry, point


def _read(hass, start=START, end=START + 12 * STEP):
    return asyncio.run(influx.async_read_influx(hass, "chosen", SENSOR, start, end))


def _point(t, watts):
    return {"time": t.isoformat(), "watts": watts}


def _record(t, watts):
    return SimpleNamespace(get_time=lambda: t, get_value=lambda: watts)


def test_influxql_closed_utc_intervals_and_gaps():
    hass, entry, _ = _fixture(unit="kW")
    zone = ZoneInfo("Europe/Vienna")
    with patch.object(influx, "_connect") as connect:
        client = connect.return_value
        client.query.return_value = [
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
            hass, START.astimezone(zone), (START + 12 * STEP).astimezone(zone)
        ) == {START: 2250.0, START + STEP: 0.0}
        hass.config_entries.async_get_entry.assert_called_once_with("chosen")
        connect.assert_called_once_with(entry.data)
        assert (
            entry.runtime_data.event_to_json.call_args.args[0]
            .data["new_state"]
            .entity_id
            == SENSOR
        )
        sql, db = client.query.call_args.args
        assert db == "home_assistant"
        assert sql.startswith('SELECT mean("value") AS "watts" FROM "kW"')
        assert "\"entity_id\" = 'roof_power'" in sql
        assert "\"domain\" = 'sensor'" in sql
        assert "time >= '2025-10-26T00:00:00Z' AND time < '2025-10-26T01:00:00Z'" in sql
        assert sql.endswith("GROUP BY time(5m) fill(none) LIMIT 12")
        client.close.assert_called_once_with()
        client.write.assert_not_called()


@pytest.mark.parametrize("as_tag", [True, False])
def test_flux_export_overrides_and_units(as_tag):
    hass, _, point = _fixture(version="2")
    point["measurement"] = "sensor__power"
    if as_tag:
        point["tags"]["unit_of_measurement"] = "W"
    else:
        point["fields"]["unit_of_measurement_str"] = "W"
    with patch.object(influx, "_connect") as connect:
        client = connect.return_value
        client.query.return_value = [
            SimpleNamespace(
                records=[_record(START, 1000), _record(START + 2 * STEP, 1350.5)]
            )
        ]
        assert _read(hass) == {START: 1000, START + 2 * STEP: 1350.5}
        (query,) = client.query.call_args.args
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
        client.write.assert_not_called()


def test_completed_windows_and_bounded_requests():
    hass, _, _ = _fixture()
    with patch.object(influx, "_connect") as connect:
        client = connect.return_value
        client.query.side_effect = [
            [_point(START, 120)],
            [_point(START + 14 * DAY, 170)],
        ]
        assert _read(hass, end=START + 14 * DAY + STEP) == {
            START: 120,
            START + 14 * DAY: 170,
        }
        first, second = (call.args[0] for call in client.query.call_args_list)
        assert first.endswith("LIMIT 4032")
        assert second.endswith("LIMIT 1")
        assert "time < '2025-11-09T00:00:00Z'" in first
        assert "time >= '2025-11-09T00:00:00Z'" in second
        client.query.side_effect = None
        client.query.return_value = [
            _point(START, 123),
            _point(START + STEP, 34),
            _point(START + 2 * STEP, 56),
        ]
        with patch.object(influx.dt_util, "utcnow", return_value=START + 2.5 * STEP):
            assert _read(hass, start=START + STEP / 2) == {START + STEP: 34}
            assert client.query.call_args.args[0].endswith("LIMIT 1")


def test_no_query_for_unknown_or_unexported_sensor():
    hass, entry, point = _fixture()
    with patch.object(influx, "_connect") as connect:
        assert influx.supported_entry(entry)
        assert not influx.supported_entry(None)
        assert not _read(hass, end=START + 368 * DAY)
        assert not _read(hass, end=START + STEP / 2)
        assert not _read(hass, start=START.replace(tzinfo=None))
        entry.domain = "other"
        assert not _read(hass)
        entry.domain = "influxdb"
        entry.state = ConfigEntryState.NOT_LOADED
        assert not _read(hass)
        entry.state = ConfigEntryState.LOADED
        point["tags"]["entity_id"] = "other"
        assert not _read(hass)
        point["tags"]["entity_id"] = "roof_power"
        entry.runtime_data.event_to_json.return_value = None
        assert not _read(hass)
        entry.runtime_data.event_to_json.return_value = point
        hass.states.get.return_value = State(
            SENSOR, "12", {"unit_of_measurement": "kWh"}
        )
        assert not _read(hass)
        hass.states.get.return_value = None
        assert not _read(hass)
        connect.assert_not_called()


def test_unsafe_export_names_rejected():
    hass, entry, point = _fixture()
    with patch.object(influx, "_connect") as connect:
        for name in ('W"\n', 'W"; DROP MEASUREMENT "W', "${other}"):
            point["measurement"] = name
            assert not _read(hass)
        point["measurement"] = "W"
        entry.data.update(api_version="2", bucket='bad") |> to(bucket: "other')
        assert not _read(hass)
        connect.assert_not_called()


def test_failure_closes_client_without_logging_credentials(caplog):
    hass, _, _ = _fixture()
    caplog.set_level("DEBUG", logger=influx.__name__)
    with patch.object(influx, "_connect") as connect:
        client = connect.return_value
        client.query.side_effect = ConnectionError("private URL fake-private")
        assert not _read(hass)
        client.close.assert_called_once_with()
        client.write.assert_not_called()
        assert "fake-private" not in caplog.text
        client.query.side_effect = None
        client.query.return_value = [_point(START, 1), _point(START, 2)]
        assert not _read(hass)


def test_flux_large_range_skips_empty_months_and_duplicate_tags():
    hass, _, _ = _fixture(version="2")
    with patch.object(influx, "_connect") as connect:
        client = connect.return_value
        client.query.side_effect = [
            [
                SimpleNamespace(
                    records=[
                        _record(START + STEP / 2, None),
                        _record(START + STEP * 2, None),
                    ]
                )
            ],
            [
                SimpleNamespace(records=[_record(START, 500)]),
                SimpleNamespace(
                    records=[_record(START, 500), _record(START + 2 * STEP, 100)]
                ),
            ],
        ]
        assert _read(hass, start=START - 360 * DAY, end=START + 6 * DAY) == {
            START: 500,
            START + 2 * STEP: 100,
        }
        probe, query = [call.args[0] for call in client.query.call_args_list]
        assert "first()" in probe and "last()" in probe
        assert 'unique(column: "_time")' in query
        assert "range(start: 2025-10-26T00:00:00Z, stop: 2025-10-26T00:15:00Z)" in query
        assert query.endswith("limit(n: 3)")


def test_native_influx_v2():
    """Exercise the actual HA formatter, HA client wrapper and Flux CSV parser offline."""
    ha = pytest.importorskip("homeassistant.components.influxdb")
    from io import BytesIO

    from influxdb_client.service.query_service import QueryService
    from urllib3.response import HTTPResponse

    hass, entry, _ = _fixture(version="2")
    entry.data.update(
        url="http://localhost:8086", organization="only-tests", verify_ssl=False
    )
    entry.runtime_data.event_to_json = ha._generate_event_to_json(ha.INFLUX_SCHEMA({}))
    body = (
        "#datatype,string,long,dateTime:RFC3339,double\n"
        "#group,false,false,false,false\n"
        "#default,_result,,,\n"
        ",result,table,_time,_value\n"
        ",,0,2025-10-26T00:00:00Z,1234.5\n"
    )
    response = HTTPResponse(
        body=BytesIO(body.encode()), preload_content=False, status=200
    )
    with patch.object(QueryService, "post_query", return_value=response) as post:
        assert _read(hass) == {START: 1234.5}
        post.assert_called_once()
        query = post.call_args.kwargs["query"].query
        assert 'r._measurement == "W"' in query
        assert 'r._field == "value"' in query
        assert 'r.entity_id == "roof_power"' in query
        assert 'r.domain == "sensor"' in query


def test_native_influx_v1():
    """Exercise InfluxQL's native result decoding with a synthetic HTTP response."""
    ha = pytest.importorskip("homeassistant.components.influxdb")
    from requests import Response, Session

    hass, entry, _ = _fixture(unit="kW")
    entry.data.update(host="localhost", port=8086, verify_ssl=True)
    entry.runtime_data.event_to_json = ha._generate_event_to_json(
        ha.INFLUX_SCHEMA({"measurement_attr": "entity_id"})
    )
    response = Response()
    response.status_code = 200
    response._content = b'{"results":[{"series":[{"name":"sensor.roof_power","columns":["time","watts"],"values":[["2025-10-26T00:00:00Z",1.25]]}]}]}'
    with patch.object(Session, "request", return_value=response) as request:
        assert _read(hass) == {START: 1250}
        request.assert_called_once()
        sql = request.call_args.kwargs["params"]["q"]
        assert 'FROM "sensor.roof_power"' in sql
        assert "\"unit_of_measurement_str\" = 'kW'" in sql
