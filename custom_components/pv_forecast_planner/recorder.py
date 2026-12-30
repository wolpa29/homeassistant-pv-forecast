# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Read completed PV power and battery statistics through HA Recorder."""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Literal

from homeassistant.components.recorder import get_instance, statistics
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, PERCENTAGE, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from sqlalchemy.exc import SQLAlchemyError

_LOGGER = logging.getLogger(__name__)
_UNITS = (UnitOfPower.WATT, UnitOfPower.KILO_WATT)
_MAX_AGE = timedelta(minutes=15)
type Period = Literal["hour", "5minute"]


def _read(
    hass: HomeAssistant,
    entity_id: str,
    start: datetime,
    end: datetime,
    period: Period,
    battery: bool,
) -> dict[datetime, float]:
    """Run both Recorder queries and the conversion in the database executor."""
    ids = {entity_id}
    meta = statistics.get_metadata(hass, statistic_ids=ids).get(entity_id)
    if (
        not meta
        or meta[1]["unit_of_measurement"] not in ((PERCENTAGE,) if battery else _UNITS)
        or meta[1]["mean_type"] != StatisticMeanType.ARITHMETIC
    ):
        return {}

    # Explicit output units avoid applying today's display conversion to older data.
    units = None if battery else {"power": UnitOfPower.WATT}
    series = statistics.statistics_during_period(
        hass, start, end, ids, period, units, {"mean"}
    )
    seconds = 3600 if period == "hour" else 300
    lo, hi = start.timestamp(), end.timestamp()
    result = {}
    for row in series.get(entity_id, ()):
        stamp, mean = row.get("start"), row.get("mean")
        if (
            stamp is None
            or not lo <= stamp <= hi - seconds
            or stamp % seconds
            or row.get("end") != stamp + seconds
            or type(mean) not in (int, float)
            or not math.isfinite(mean)
            or mean < 0
            or (battery and mean > 100)
        ):
            continue
        result[datetime.fromtimestamp(stamp, UTC)] = float(mean)
    return result


async def _async_read(
    hass: HomeAssistant,
    entity_id: str,
    start: datetime,
    end: datetime,
    period: Period,
    *,
    require_live: bool = True,
    battery: bool = False,
) -> dict[datetime, float]:
    if (
        not entity_id
        or "recorder" not in hass.config.components
        or start.utcoffset() is None
        or end.utcoffset() is None
    ):
        return {}
    now = dt_util.utcnow()
    # Do UTC comparisons so both occurrences of a repeated local hour survive.
    start, end = start.astimezone(UTC), min(end.astimezone(UTC), now)
    if start >= end:
        return {}

    recent = require_live and period == "5minute" and end >= now - _MAX_AGE
    if recent:
        # Recorder can carry a frozen state forward even if the device stopped
        # reporting. An offline inverter must not bias a live nowcast.
        state = hass.states.get(entity_id)
        if (
            not state
            or state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) not in _UNITS
            or state.last_reported < now - _MAX_AGE
        ):
            return {}
        try:
            value = float(state.state)
        except (ValueError, TypeError):
            return {}
        if not math.isfinite(value) or value < 0:
            return {}

    try:
        result = await get_instance(hass).async_add_executor_job(
            _read, hass, entity_id, start, end, period, battery
        )
    except (
        HomeAssistantError,
        SQLAlchemyError,
        LookupError,
        OSError,
        RuntimeError,
    ) as err:
        _LOGGER.debug("Recorder unavailable for PV readings (%s)", type(err).__name__)
        return {}
    if recent and result and max(result) < end - _MAX_AGE:
        return {}
    return result


async def async_read_power(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Return hourly mean watts keyed by UTC interval start in [start, end)."""
    return await _async_read(hass, entity_id, start, end, "hour")


async def async_read_recent(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Return five-minute mean watts for complete intervals without filling gaps."""
    return await _async_read(hass, entity_id, start, end, "5minute")


async def async_read_intervals(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Read past periods even if the inverter is currently unreachable."""
    return await _async_read(hass, entity_id, start, end, "5minute", require_live=False)


async def async_read_battery(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Return only five-minute means stored as percentages in the range 0–100."""
    return await _async_read(
        hass, entity_id, start, end, "5minute", require_live=False, battery=True
    )
