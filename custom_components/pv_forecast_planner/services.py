# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Read the total or one array and refresh the entire site in one request."""

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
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
        site = coordinator()
        target = site.site
        if entity_id := call.data.get("entity_id"):
            entity = er.async_get(hass).async_get(entity_id)
            if (
                not entity
                or entity.platform != DOMAIN
                or entity.config_entry_id != site.entry.entry_id
            ):
                raise problem("unknown_sensor")
            if entity.config_subentry_id:
                target = site.arrays.get(entity.config_subentry_id)
            elif entity.unique_id.startswith(f"{site.entry.entry_id}_primary_"):
                target = site.arrays["primary"]
            if target is None:
                raise problem("unknown_sensor")
        now = dt_util.utcnow()
        current = window(target.data, now, site.zone, target.config.forecast_days)
        if current is None or not target.expires_at or now >= target.expires_at:
            raise problem("no_forecast")
        return {
            "generated_at": target.data.generated_at.isoformat(),
            "status": target.status,
            "interval_minutes": 15,
            "valid_until": current.end.isoformat(),
            "expires_at": target.expires_at.isoformat(),
            "forecast": [row.copy() for row in target.series],
        }

    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_FORECAST, refresh, schema=vol.Schema({})
    )
    hass.services.async_register(
        DOMAIN,
        "get_forecast",
        get_forecast,
        schema=vol.Schema({vol.Optional("entity_id"): cv.entity_id}),
        supports_response=SupportsResponse.ONLY,
    )
