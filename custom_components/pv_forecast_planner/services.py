"""Read and refresh the predicted solar production."""

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SERVICE_UPDATE_FORECAST
from .coordinator import PvForecastCoordinator, problem
from .timeline import window


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    def coordinator() -> PvForecastCoordinator:
        if not (entries := hass.config_entries.async_loaded_entries(DOMAIN)):
            raise problem("not_loaded")
        return entries[0].runtime_data

    async def refresh(call: ServiceCall) -> None:
        target = coordinator()
        await target.async_request_refresh()
        if not target.last_update_success:
            raise problem("refresh_failed")

    async def get_forecast(call: ServiceCall) -> dict:
        target = coordinator()
        current = window(
            target.data, dt_util.utcnow(), target.zone, target.config.forecast_days
        )
        if current is None:
            raise problem("no_forecast")
        return {
            "generated_at": target.data.generated_at.isoformat(),
            "status": target.status,
            "interval_minutes": 15,
            "valid_until": current.end.isoformat(),
            "expires_at": target.expires_at.isoformat(),
            "forecast": [row.copy() for row in target.series[0]],
            "safe_forecast": [row.copy() for row in target.series[1]],
        }

    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_FORECAST, refresh, schema=vol.Schema({})
    )
    hass.services.async_register(
        DOMAIN,
        "get_forecast",
        get_forecast,
        schema=vol.Schema({}),
        supports_response=SupportsResponse.ONLY,
    )
