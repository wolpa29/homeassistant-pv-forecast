# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""PV Forecast."""

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_entity_registry_updated_event
from homeassistant.helpers.typing import ConfigType

from .const import CONF_PRODUCTION, DEFAULT_NAME, DOMAIN
from .coordinator import PvEntry, PvForecastCoordinator, cache_store
from .frontend import async_register_card
from .history import async_register_history
from .learning import learning_store, weather_store
from .overlay import trace_store
from .resolution import fine_store
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = (Platform.SENSOR,)
_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions independently of entry load state."""
    async_setup_services(hass)
    async_register_history(hass)
    await async_register_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PvEntry) -> bool:
    # Only replace the previous default label, leaving custom names and all
    # registry identifiers intact. The original domain remains the API.
    if entry.title == "PV Forecast Planner":
        hass.config_entries.async_update_entry(entry, title=DEFAULT_NAME)
    coordinator = entry.runtime_data = PvForecastCoordinator(hass, entry)
    await coordinator.async_prepare()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    meters = [meter for meter in coordinator.production.values() if meter]
    if meters:

        @callback
        def renamed(event):
            old = event.data.get("old_entity_id")
            if not old:
                return
            new = event.data["entity_id"]
            for key, meter in coordinator.production.items():
                if meter != old:
                    continue
                entries = hass.config_entries
                if key == "primary":
                    source = "options" if CONF_PRODUCTION in entry.options else "data"
                    fields = {**getattr(entry, source), CONF_PRODUCTION: new}
                    entries.async_update_entry(entry, **{source: fields})
                elif sub := entry.subentries.get(key):
                    entries.async_update_subentry(
                        entry, sub, data={**sub.data, CONF_PRODUCTION: new}
                    )
                break

        entry.async_on_unload(
            async_track_entity_registry_updated_event(hass, meters, renamed)
        )
    coordinator.async_start()
    return True


async def _reload(hass: HomeAssistant, entry: PvEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: PvEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: PvEntry) -> None:
    """Remove only the local forecast and learning caches of this site."""
    await cache_store(hass, entry).async_remove()
    await learning_store(hass, entry).async_remove()
    await weather_store(hass, entry).async_remove()
    await fine_store(hass, entry).async_remove()
    await trace_store(hass, entry).async_remove()


async def async_migrate_entry(hass: HomeAssistant, entry: PvEntry) -> bool:
    """Keep normal forecast IDs, saved measurements and user names intact."""
    if entry.version > 2:
        return False
    if entry.version == 2 and entry.minor_version >= 3:
        return True
    # Only inspect the old reference in this integration. A cleared option
    # overrides an earlier selection in the original setup data.
    legacy = "influx_entry_id"
    was_enabled = bool(entry.options.get(legacy, entry.data.get(legacy)))
    retired = {legacy}
    if (entry.version, entry.minor_version) < (2, 2):
        retired.add("safe_forecast_factor")
        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.domain != "sensor" or entity.platform != DOMAIN:
                continue
            uid = entity.unique_id
            if uid == f"{entry.entry_id}_load_plan" or (
                uid.startswith(f"{entry.entry_id}_")
                and uid.endswith("_safe_forecast_power")
            ):
                registry.async_remove(entity.entity_id)

    def cleaned(values):
        return {key: value for key, value in values.items() if key not in retired}

    for sub in entry.subentries.values():
        if not retired.isdisjoint(sub.data):
            was_enabled |= bool(sub.data.get(legacy))
            hass.config_entries.async_update_subentry(
                entry, sub, data=cleaned(sub.data)
            )
    hass.config_entries.async_update_entry(
        entry,
        version=2,
        minor_version=3,
        data=cleaned(entry.data),
        options=cleaned(entry.options),
    )
    if was_enabled:
        _LOGGER.warning(
            "PV Forecast now uses Recorder for history. To use InfluxDB again, "
            "configure a separate read-only connection in PV Forecast settings"
        )
    return True
