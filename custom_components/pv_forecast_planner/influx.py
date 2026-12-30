# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Read five-minute power means using only PV Forecast's own InfluxDB options."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import aiohttp
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from yarl import URL

_LOGGER = logging.getLogger(__name__)
_STEP = timedelta(minutes=5)
_CHUNK = timedelta(days=14)
_MAX_SPAN = timedelta(days=367)
_BUDGET = 45
_MAX_BYTES = 2 * 1024 * 1024
_NAME = re.compile(r"[\w .:/-]{1,128}")
_UNITS = {UnitOfPower.WATT: 1.0, UnitOfPower.KILO_WATT: 1000.0}
_CONNECTION_ERRORS = (
    aiohttp.ClientError,
    OSError,
    ValueError,
    LookupError,
    TypeError,
    csv.Error,
    OverflowError,
)


class _Series(NamedTuple):
    measurement: str
    object_id: str
    unit: str
    unit_column: str | None


def _check_config(config: Mapping) -> str | None:
    """Only allow HTTP(S) base URLs and literal, bounded query identifiers."""
    raw = config.get("url", "")
    try:
        url = URL(raw)
        if (
            url.scheme not in ("http", "https")
            or not url.host
            or not url.port
            or url.user is not None
            or url.password is not None
            or any(c in raw for c in "?#\\")
            or any(ord(c) < 33 for c in raw)
        ):
            return "invalid_url"
    except (TypeError, ValueError, UnicodeError):
        return "invalid_url"
    version = config.get("api_version")
    if version not in ("1", "2"):
        return "invalid_influx"
    names = (
        ("database", "username", "password")
        if version == "1"
        else ("org", "bucket", "token")
    )
    for key in names:
        value = config.get(key)
        if (
            not isinstance(value, str)
            or not value.strip()
            or any(ord(c) < 32 for c in value)
        ):
            return "invalid_influx"
    if version == "1" and ":" in config["username"]:
        return "invalid_influx"
    if version == "2" and not _NAME.fullmatch(config["bucket"]):
        return "invalid_influx"
    measurement = config.get("measurement", "")
    if not isinstance(measurement, str) or (
        measurement and not _NAME.fullmatch(measurement)
    ):
        return "invalid_influx"
    if config.get("unit_column", "none") not in (
        "none",
        "unit_of_measurement",
        "unit_of_measurement_str",
    ):
        return "invalid_influx"
    return None


def _series(config, state) -> _Series | None:
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit not in _UNITS or not re.fullmatch(r"sensor\.[a-z0-9_]+", state.entity_id):
        return None
    measurement = config.get("measurement") or unit
    if measurement in _UNITS and measurement != unit:
        return None
    column = config.get("unit_column", "none")
    return _Series(
        measurement, state.object_id, unit, None if column == "none" else column
    )


def _influxql(series: _Series, start: str, end: str, limit: int) -> str:
    where = (
        f""" AND "{series.unit_column}" = '{series.unit}'"""
        if series.unit_column
        else ""
    )
    return (
        f'SELECT mean("value") AS "watts" FROM "{series.measurement}" '
        f"""WHERE "domain" = 'sensor' AND "entity_id" = '{series.object_id}'{where} """
        f"AND time >= '{start}' AND time < '{end}' "
        f"GROUP BY time(5m) fill(none) LIMIT {limit}"
    )


def _flux_source(bucket: str, series: _Series, start: str, end: str) -> str:
    return (
        f'from(bucket: "{bucket}") |> range(start: {start}, stop: {end})'
        f' |> filter(fn: (r) => r._measurement == "{series.measurement}"'
        f' and r.domain == "sensor" and r.entity_id == "{series.object_id}")'
    )


def _flux_bounds(bucket: str, series: _Series, start: str, end: str) -> str:
    """Return at most two timestamps, so a new array skips empty months."""
    return (
        "points = "
        + _flux_source(bucket, series, start, end)
        + ' |> filter(fn: (r) => r._field == "value")\n'
        'early = points |> first() |> keep(columns: ["_time"]) |> group()'
        ' |> sort(columns: ["_time"]) |> limit(n: 1)\n'
        'late = points |> last() |> keep(columns: ["_time"]) |> group()'
        ' |> sort(columns: ["_time"], desc: true) |> limit(n: 1)\n'
        "union(tables: [early, late])"
    )


def _flux(bucket: str, series: _Series, start: str, end: str, limit: int) -> str:
    # Under a custom measurement HA may store the unit as a separate field.
    # Pair fields by timestamp before applying the unit filter and averaging.
    if series.unit_column == "unit_of_measurement_str":
        fields = (
            ' |> filter(fn: (r) => r._field == "value" or r._field == "unit_of_measurement_str")'
            ' |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")'
            f' |> filter(fn: (r) => r.unit_of_measurement_str == "{series.unit}")'
            ' |> rename(columns: {value: "_value"})'
        )
    else:
        fields = ' |> filter(fn: (r) => r._field == "value")'
        if series.unit_column:
            fields += f' |> filter(fn: (r) => r.unit_of_measurement == "{series.unit}")'
    return (
        _flux_source(bucket, series, start, end)
        + fields
        + ' |> group(columns: ["_start", "_stop"])'
        ' |> unique(column: "_time")'
        ' |> aggregateWindow(every: 5m, fn: mean, createEmpty: false, timeSrc: "_start")'
        f" |> limit(n: {limit})"
    )


def _parse_v1(raw: bytes) -> list:
    """InfluxQL can report errors inside a successful HTTP response."""
    data = json.loads(raw)
    if not isinstance(data, dict) or "error" in data or not data.get("results"):
        raise ValueError
    rows = []
    for result in data["results"]:
        if not isinstance(result, dict) or "error" in result or result.get("partial"):
            raise ValueError
        for series in result.get("series", []):
            if not isinstance(series, dict) or series.get("partial"):
                raise ValueError
            columns = series["columns"]
            if columns != ["time", "watts"]:
                raise ValueError
            for stamp, value in series["values"]:
                rows.append((stamp, value))
    return rows


def _parse_v2(raw: bytes) -> list:
    """Handle annotated Flux CSV with repeated headers, including bounds queries."""
    columns = None
    rows = []
    for row in csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True):
        if not row or row[0].startswith("#"):
            continue
        if "_time" in row:
            columns = row
            continue
        if not columns or "error" in row or len(row) != len(columns):
            raise ValueError
        item = dict(zip(columns, row, strict=True))
        value = item.get("_value")
        rows.append((item["_time"], float(value) if value else None))
    return rows


async def _query(hass, config, query):
    """Send only a fixed read query. Never forward credentials to a redirect."""
    url = config["url"].rstrip("/")
    if config["api_version"] == "2":
        endpoint = url + "/api/v2/query"
        params = {"org": config["org"]}
        headers = {
            "Authorization": "Token " + config["token"],
            "Content-Type": "application/vnd.flux",
            "Accept": "application/csv",
        }
        body = query.encode()
        parse = _parse_v2
    else:
        endpoint = url + "/query"
        params = {"db": config["database"]}
        auth = aiohttp.encode_basic_auth(config["username"], config["password"])
        headers = {"Authorization": auth, "Accept": "application/json"}
        body = {"q": query}
        parse = _parse_v1
    async with async_get_clientsession(hass).post(
        endpoint,
        params=params,
        data=body,
        headers=headers,
        timeout=aiohttp.ClientTimeout(total=12),
        allow_redirects=False,
    ) as response:
        if response.status in (401, 403):
            raise PermissionError
        if response.status != 200:
            raise ConnectionError
        raw = bytearray()
        async for part in response.content.iter_chunked(65536):
            raw.extend(part)
            if len(raw) > _MAX_BYTES:
                raise ValueError
    return await hass.async_add_executor_job(parse, bytes(raw))


async def async_validate_influx(hass: HomeAssistant, config: Mapping) -> str | None:
    """Test read access without requiring production or a configured meter."""
    if error := _check_config(config):
        return error
    if config["api_version"] == "2":
        query = f'from(bucket: "{config["bucket"]}") |> range(start: -5m)'
        # Home Assistant buckets may contain mixed numeric and string fields.
        # Discard the values before grouping so validation only handles times.
        query += (
            ' |> filter(fn: (r) => r._field == "value") |> limit(n: 1)'
            ' |> keep(columns: ["_time"]) |> group() |> limit(n: 1)'
        )
    else:
        measurement = config.get("measurement") or "W"
        query = f'SELECT mean("value") AS "watts" FROM "{measurement}" WHERE time >= now() - 5m LIMIT 1'
    try:
        await _query(hass, config, query)
    except PermissionError:
        return "invalid_auth"
    except _CONNECTION_ERRORS:
        return "cannot_connect"
    return None


def _utc(stamp: datetime) -> str:
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


async def _read(hass, config, series, start, end):
    flux = config["api_version"] == "2"
    result = {}
    if flux and end - start > 2 * _CHUNK:
        query = _flux_bounds(config["bucket"], series, _utc(start), _utc(end))
        times = [
            datetime.fromisoformat(t) for t, _ in await _query(hass, config, query)
        ]
        if not times:
            return {}
        first = (min(times) - start) // _STEP
        last = (max(times) - start) // _STEP
        end = min(end, start + (last + 1) * _STEP)
        start += max(0, first) * _STEP
    while start < end:
        stop = min(start + _CHUNK, end)
        args = (series, _utc(start), _utc(stop), (stop - start) // _STEP)
        query = _flux(config["bucket"], *args) if flux else _influxql(*args)
        for raw, mean in await _query(hass, config, query):
            if isinstance(raw, str):
                raw = datetime.fromisoformat(raw)
            if (
                not isinstance(raw, datetime)
                or raw.utcoffset() is None
                or not start <= raw < stop
                or raw.timestamp() % 300
                or type(mean) not in (int, float)
                or not math.isfinite(mean)
                or mean < 0
            ):
                continue
            stamp = raw.astimezone(UTC)
            watts = mean * _UNITS[series.unit]
            if not math.isfinite(watts):
                continue
            if stamp in result and result[stamp] != watts:
                return {}
            result[stamp] = watts
        start = stop
    return result


async def async_read_influx(
    hass: HomeAssistant, config: Mapping, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Read closed UTC five-minute means in watts, falling back to Recorder."""
    if (
        not isinstance(config, Mapping)
        or not config
        or not entity_id
        or start.utcoffset() is None
        or end.utcoffset() is None
    ):
        return {}
    first = start.astimezone(UTC)
    last = min(end.astimezone(UTC), dt_util.utcnow())
    if not timedelta(0) < last - first <= _MAX_SPAN:
        return {}
    first = datetime.fromtimestamp(math.ceil(first.timestamp() / 300) * 300, UTC)
    last = datetime.fromtimestamp(math.floor(last.timestamp() / 300) * 300, UTC)
    if first >= last or not (state := hass.states.get(entity_id)):
        return {}
    try:
        if _check_config(config) or not (series := _series(config, state)):
            return {}
        async with asyncio.timeout(_BUDGET):
            return await _read(hass, config, series, first, last)
    except _CONNECTION_ERRORS as exc:
        # Never log connection details, queries or response bodies.
        _LOGGER.warning(
            "PV Forecast cannot read InfluxDB (%s). Using available history and Recorder",
            type(exc).__name__,
        )
        return {}
