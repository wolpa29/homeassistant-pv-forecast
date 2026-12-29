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
    return {
        "wh_hours": {
            p.timestamp.isoformat(): round(p.pv_power_w / 4, 3)
            for p in target.data.forecast_points
        }
    }
