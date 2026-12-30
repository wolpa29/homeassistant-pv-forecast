# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Surface PV production estimates to the native Home Assistant Energy dashboard."""

from homeassistant.components.energy.types import SolarForecastType
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .timeline import window


async def async_get_solar_forecast(
    hass: HomeAssistant, config_entry_id: str
) -> SolarForecastType | None:
    """Provide Wh at the beginning of each 15-minute period, including the UTC offset."""
    entry = hass.config_entries.async_get_entry(config_entry_id)
    if (
        entry is None
        or entry.domain != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
    ):
        return None
    target = entry.runtime_data
    now = dt_util.utcnow()
    if (
        not target.expires_at
        or now >= target.expires_at
        or not window(target.data, now, target.zone, target.config.forecast_days)
    ):
        return None
    # A refresh starts a new curve at the current quarter hour. Include only
    # actually issued earlier quarters from today. Never sum a partial site.
    day = now.astimezone(target.zone).date()
    first = target.data.forecast_points[0].timestamp
    series = list(target.trace.points.values())
    earlier = {}
    if series:
        for stamp in sorted(series[0]):
            if stamp >= first or stamp.astimezone(target.zone).date() != day:
                continue
            if all(stamp in points for points in series):
                earlier[stamp.isoformat()] = round(
                    sum(points[stamp] for points in series) / 4, 3
                )
    earlier.update(
        (p.timestamp.isoformat(), round(p.pv_power_w / 4, 3))
        for p in target.data.forecast_points
    )
    return {"wh_hours": earlier}
