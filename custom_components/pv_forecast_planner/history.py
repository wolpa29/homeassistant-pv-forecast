# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Preserve original forecasts for a fair comparison with measured production."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta, tzinfo

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, PERCENTAGE, UnitOfPower
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .overlay import MAX_PAST_HOURS
from .pv.adaptive import daylight_hour
from .pv.forecast import PvForecastResult
from .pv.physical_model import solar_position
from .pv.weather import INTERVAL
from .timeline import utc_time, validate_curve

_DAYS = 60
_HORIZONS = ("today", "tomorrow")
_DAY = timedelta(days=1)
_NIGHT_TOLERANCE_W = 50


def _slots(day: date, zone: tzinfo) -> list[datetime]:
    """Iterate in UTC so the repeated autumn hour is counted twice."""
    start = datetime.combine(day, time.min, zone).astimezone(UTC)
    end = datetime.combine(day + _DAY, time.min, zone).astimezone(UTC)
    return [start + i * INTERVAL for i in range((end - start) // INTERVAL)]


def _summary(slots: list[datetime], zone: tzinfo, values: list) -> tuple[float, list]:
    """Sum energy before grouping repeated hours for the 24-hour chart."""
    bins = [[] for _ in range(24)]
    for slot, value in zip(slots, values, strict=True):
        bins[slot.astimezone(zone).hour].append(value)
    return (
        sum(v for v in values if v is not None) / 4000,
        [sum(b) / len(b) if b and None not in b else None for b in bins],
    )


def capture(
    archive: dict,
    curve: PvForecastResult,
    zone: tzinfo,
    *,
    latitude: float,
    longitude: float,
) -> None:
    """Freeze each horizon once, only when all daylight intervals are present."""
    try:
        validate_curve(curve)
    except ValueError:
        return
    generated = utc_time(curve.generated_at)
    today = generated.astimezone(zone).date()
    cutoff = (today - _DAYS * _DAY).isoformat()
    for key in list(archive):
        if key < cutoff:
            del archive[key]
    powers = {utc_time(p.timestamp): p.pv_power_w for p in curve.forecast_points}
    for offset, horizon in enumerate(_HORIZONS):
        day = today + offset * _DAY
        key = day.isoformat()
        stored = archive.get(key, {})
        if not isinstance(stored, dict) or horizon in stored:
            continue
        slots = _slots(day, zone)
        # Match Recorder's hourly means and the learner. A missing hour
        # after sunset must not invalidate an otherwise complete day.
        elevations = {
            hour: solar_position(
                hour + timedelta(minutes=30),
                latitude,
                longitude,
                getattr(zone, "key", "UTC"),
                180,
                0,
            )["solar_elevation_deg"]
            for hour in {t.replace(minute=0) for t in slots}
        }
        daylight = [daylight_hour(elevations[t.replace(minute=0)]) for t in slots]
        if not any(daylight) or any(
            light and (t < generated or t not in powers)
            for t, light in zip(slots, daylight, strict=True)
        ):
            continue
        # A run starting before dawn may omit earlier night slots.
        energy, hourly = _summary(slots, zone, [powers.get(t) for t in slots])
        if not stored:
            stored = archive[key] = {
                "start": slots[0].isoformat(),
                "daylight": daylight,
                # Sunrise and sunset can still produce power in a mostly dark hour.
                "twilight": [
                    int(h.timestamp()) for h, e in elevations.items() if -6 <= e <= 0
                ],
            }
        stored[horizon] = {
            "generated_at": generated.isoformat(),
            "kwh": energy,
            "hourly": hourly,
        }


def _power(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def _actual(
    slots: list, daylight: list, measurements: dict, zone: tzinfo, twilight=()
) -> tuple | None:
    """Use hourly Recorder means. Reject daylight gaps and frozen night readings."""
    hours = [t.replace(minute=0) for t in slots]
    lit = {h for h, light in zip(hours, daylight, strict=True) if light}
    values = []
    for h in hours:
        value = measurements.get(h)
        if value is None:
            if h in lit:
                return None
        elif not _power(value) or (
            h not in lit
            and value > _NIGHT_TOLERANCE_W
            and h.timestamp() not in twilight
        ):
            return None
        values.append(value)
    return _summary(slots, zone, values)


def history(
    archive: dict, measurements: dict[datetime, float], zone: tzinfo, now: datetime
) -> list[dict]:
    """Return closed local days with measured energy and at least one original."""
    today = now.astimezone(zone).date()
    rows = []
    for age in range(_DAYS, 0, -1):
        day = today - age * _DAY
        if not isinstance(stored := archive.get(day.isoformat()), dict):
            continue
        slots = _slots(day, zone)
        daylight = stored.get("daylight")
        if (
            not slots
            or stored.get("start") != slots[0].isoformat()
            or not isinstance(daylight, list)
            or len(daylight) != len(slots)
            or not all(isinstance(v, bool) for v in daylight)
            or not any(daylight)
        ):
            continue
        twilight = stored.get("twilight", [])
        if (
            not isinstance(twilight, list)
            or (actual := _actual(slots, daylight, measurements, zone, twilight))
            is None
        ):
            continue
        row = {
            "date": day.isoformat(),
            "hours": [t.astimezone(zone).hour for t in slots[::4]],
            "actual_kwh": actual[0],
            "actual": actual[1],
        }
        for offset, horizon in enumerate(_HORIZONS):
            run = stored.get(horizon)
            row[horizon] = [None] * 24
            row[f"{horizon}_kwh"] = row[f"{horizon}_generated_at"] = None
            if not isinstance(run, dict):
                continue
            try:
                issued = utc_time(datetime.fromisoformat(run["generated_at"]))
            except (KeyError, ValueError, TypeError):
                continue
            hourly = run.get("hourly")
            if (
                issued.astimezone(zone).date() == day - offset * _DAY
                and issued <= slots[daylight.index(True)]
                and _power(run.get("kwh"))
                and isinstance(hourly, list)
                and len(hourly) == 24
                and all(v is None or _power(v) for v in hourly)
            ):
                row[horizon] = hourly.copy()
                row[f"{horizon}_kwh"] = run["kwh"]
                row[f"{horizon}_generated_at"] = issued.isoformat()
        if any(row[f"{h}_kwh"] is not None for h in _HORIZONS):
            rows.append(row)
    return rows


def combine_history(histories: list[list[dict]]) -> list[dict]:
    """Only add arrays that cover the same day and forecast runs."""
    if not histories:
        return []
    tables = [{row["date"]: row for row in rows} for rows in histories]
    result = []
    for day in sorted(set.intersection(*(set(table) for table in tables))):
        rows = [table[day] for table in tables]
        if any(r["hours"] != rows[0]["hours"] for r in rows):
            continue
        total = {"date": day, "hours": rows[0]["hours"]}
        for series in ("actual", *_HORIZONS):
            if series != "actual":
                key = f"{series}_generated_at"
                runs = {r.get(key) for r in rows}
                if (
                    len(runs) != 1
                    or None in runs
                    or any(r.get(f"{series}_kwh") is None for r in rows)
                ):
                    total[key] = total[f"{series}_kwh"] = None
                    total[series] = [None] * 24
                    continue
                total[key] = rows[0][key]
            total[f"{series}_kwh"] = sum(r[f"{series}_kwh"] for r in rows)
            total[series] = [
                sum(values) if None not in values else None
                for values in zip(*(r[series] for r in rows), strict=True)
            ]
        if any(total[f"{h}_kwh"] is not None for h in _HORIZONS):
            result.append(total)
    return result


@callback
def async_register_history(hass: HomeAssistant) -> None:
    """Register the read-only history command once for the integration."""
    websocket_api.async_register_command(hass, _ws_history)
    websocket_api.async_register_command(hass, _ws_overlay)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/history", vol.Required("entity_id"): cv.entity_id}
)
@callback
def _ws_history(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    if resolved := _resolve(hass, connection, msg):
        site, key = resolved
        days = site.histories.get(key, []) if all(_meters(site, key)) else []
        connection.send_result(msg["id"], {"days": days})


def _past_hours(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_PAST_HOURS:
        raise vol.Invalid(f"Expected whole hours from 1 to {MAX_PAST_HOURS}")
    return value


def _optional_sensor(
    hass, connection, entity_id: str | None, units: tuple[str, ...]
) -> str | None:
    """Distinguish omitted (no column) from inaccessible (empty column)."""
    if entity_id is None:
        return None
    if (
        entity_id.startswith("sensor.")
        and valid_entity_id(entity_id)
        and connection.user.permissions.check_entity(entity_id, POLICY_READ)
        and (state := hass.states.get(entity_id))
        and state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) in units
    ):
        return entity_id
    return ""


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/overlay",
        vol.Required("entity_id"): cv.entity_id,
        vol.Optional("past_hours", default=24): _past_hours,
        vol.Optional("battery_entity"): str,
        vol.Optional("grid_entity"): str,
    }
)
@websocket_api.async_response
async def _ws_overlay(hass, connection, msg):
    if resolved := _resolve(hass, connection, msg):
        site, key = resolved
        battery = _optional_sensor(
            hass, connection, msg.get("battery_entity"), (PERCENTAGE,)
        )
        grid = _optional_sensor(
            hass,
            connection,
            msg.get("grid_entity"),
            (UnitOfPower.WATT, UnitOfPower.KILO_WATT),
        )
        result = await site.trace.async_overlay(
            key, past_hours=msg["past_hours"], battery_entity=battery, grid_entity=grid
        )
        connection.send_result(msg["id"], result)


def _meters(site, key):
    return (
        list(site.production.values()) if key == "total" else [site.production.get(key)]
    )


def _resolve(hass, connection, msg):
    """Both history views require read access to every contributing power sensor."""
    entity_id = msg["entity_id"]
    check = connection.user.permissions.check_entity
    if not check(entity_id, POLICY_READ):
        connection.send_error(
            msg["id"], websocket_api.ERR_UNAUTHORIZED, "Not authorized"
        )
        return
    registry = er.async_get(hass)
    entity = registry.async_get(entity_id)
    if entity and entity.platform == DOMAIN and not entity.disabled_by:
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            if entity.config_entry_id != entry.entry_id:
                continue
            key = entity.config_subentry_id or (
                "primary"
                if entity.unique_id.startswith(f"{entry.entry_id}_primary_")
                else "total"
            )
            prefix = entry.entry_id if key == "total" else f"{entry.entry_id}_{key}"
            if entity.unique_id != f"{prefix}_forecast_power":
                break
            site = entry.runtime_data
            sensors = _meters(site, key)
            if any(s and not check(s, POLICY_READ) for s in sensors):
                connection.send_error(
                    msg["id"], websocket_api.ERR_UNAUTHORIZED, "Not authorized"
                )
                return
            return site, key
    connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown forecast")
