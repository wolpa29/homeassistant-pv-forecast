# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Optional read-only access to the power series exported by HA's InfluxDB entry."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import NamedTuple

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_STATE_CHANGED,
    UnitOfPower,
)
from homeassistant.core import Event, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)
_STEP = timedelta(minutes=5)
_CHUNK = timedelta(days=14)
_MAX_SPAN = timedelta(days=367)
_BUDGET = 45
_NAME = re.compile(r"[\w .:/-]{1,128}")
_UNITS = {UnitOfPower.WATT: 1.0, UnitOfPower.KILO_WATT: 1000.0}


class _Series(NamedTuple):
    measurement: str
    object_id: str
    unit: str
    unit_column: str | None


def supported_entry(entry: ConfigEntry | None) -> bool:
    """Check the selected, loaded integration without importing optional clients."""
    return (
        entry is not None
        and entry.domain == "influxdb"
        and entry.state is ConfigEntryState.LOADED
        and entry.data.get("api_version") in ("1", "2")
        and callable(
            getattr(getattr(entry, "runtime_data", None), "event_to_json", None)
        )
    )


def _series(entry, state: State) -> _Series | None:
    """Resolve HA's actual include filters, entity overrides and measurement mode."""
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit not in _UNITS or not re.fullmatch(r"sensor\.[a-z0-9_]+", state.entity_id):
        return None
    # Ask the writer's pure formatter only. No event is fired and no state changed.
    # A numeric probe still resolves the schema when the inverter is offline.
    probe = State(state.entity_id, "0", state.attributes)
    point = entry.runtime_data.event_to_json(
        Event(EVENT_STATE_CHANGED, {"new_state": probe})
    )
    if not point:
        return None
    tags = point["tags"]
    if (
        tags.get("domain") != "sensor"
        or tags.get("entity_id") != state.object_id
        or not _NAME.fullmatch(point["measurement"])
    ):
        return None
    column = None
    if ATTR_UNIT_OF_MEASUREMENT in tags:
        if tags[ATTR_UNIT_OF_MEASUREMENT] != unit:
            return None
        column = ATTR_UNIT_OF_MEASUREMENT
    elif "unit_of_measurement_str" in point["fields"]:
        column = "unit_of_measurement_str"
    return _Series(point["measurement"], state.object_id, unit, column)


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


def _connect(data):
    """Reuse HA's TLS, authentication and URL handling in a separate read session."""
    from homeassistant.components.influxdb import get_influx_connection

    return get_influx_connection(data)


def _query(client, *args):
    """Normalize provider-specific parser errors without exposing response bodies."""
    try:
        return client.query(*args)
    except Exception as exc:
        raise ConnectionError(type(exc).__name__) from exc


def _utc(stamp: datetime) -> str:
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _read(entry, state, start, end, deadline):
    series = _series(entry, state)
    if not series:
        return {}
    data = entry.data
    flux = data["api_version"] == "2"
    if flux and not _NAME.fullmatch(data["bucket"]):
        return {}
    client = _connect(data)
    result = {}
    try:
        if flux and end - start > 2 * _CHUNK:
            query = _flux_bounds(data["bucket"], series, _utc(start), _utc(end))
            times = [
                r.get_time() for table in _query(client, query) for r in table.records
            ]
            if not times:
                return {}
            first = (min(times) - start) // _STEP
            last = (max(times) - start) // _STEP
            end = min(end, start + (last + 1) * _STEP)
            start += max(0, first) * _STEP
        while start < end:
            if monotonic() >= deadline:
                return {}
            stop = min(start + _CHUNK, end)
            args = (
                series,
                _utc(start),
                _utc(stop),
                (stop - start) // _STEP,
            )
            if flux:
                tables = _query(client, _flux(data["bucket"], *args))
                rows = (
                    (r.get_time(), r.get_value())
                    for table in tables
                    for r in table.records
                )
            else:
                points = _query(client, _influxql(*args), data["database"])
                rows = ((p["time"], p.get("watts")) for p in points)
            for raw, mean in rows:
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
                    # Conflicting aggregates must not be silently summed.
                    return {}
                result[stamp] = watts
            start = stop
    finally:
        client.close()
    return result


async def async_read_influx(
    hass: HomeAssistant, entry_id: str, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Return observed, closed UTC five-minute means in watts for [start, end)."""
    if (
        not entry_id
        or not entity_id
        or start.utcoffset() is None
        or end.utcoffset() is None
    ):
        return {}
    entry = hass.config_entries.async_get_entry(entry_id)
    state = hass.states.get(entity_id)
    if not supported_entry(entry) or not state:
        return {}
    first = start.astimezone(UTC)
    last = min(end.astimezone(UTC), dt_util.utcnow())
    if not timedelta(0) < last - first <= _MAX_SPAN:
        return {}
    first = datetime.fromtimestamp(math.ceil(first.timestamp() / 300) * 300, UTC)
    last = datetime.fromtimestamp(math.floor(last.timestamp() / 300) * 300, UTC)
    if first >= last:
        return {}
    try:
        async with asyncio.timeout(_BUDGET):
            return await hass.async_add_executor_job(
                _read, entry, state, first, last, monotonic() + _BUDGET
            )
    except (
        ArithmeticError,
        AttributeError,
        HomeAssistantError,
        ImportError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        # HA's client exceptions can include the full URL, credentials or query.
        _LOGGER.debug("InfluxDB power history unavailable (%s)", type(exc).__name__)
        return {}
