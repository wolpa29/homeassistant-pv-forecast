"""PV Forecast."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .const import DEFAULT_NAME, DOMAIN
from .coordinator import PvEntry, PvForecastCoordinator, cache_store
from .frontend import async_register_card
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = (Platform.SENSOR,)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions independently of entry load state."""
    async_setup_services(hass)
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
    coordinator.async_start()
    return True


async def _reload(hass: HomeAssistant, entry: PvEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: PvEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: PvEntry) -> None:
    """Remove only this entry's cached curve."""
    await cache_store(hass, entry).async_remove()


async def async_migrate_entry(hass: HomeAssistant, entry: PvEntry) -> bool:
    """Retire the 0.2.x schedule sensor while preserving the PV registry entries."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        registry = er.async_get(hass)
        legacy_id = f"{entry.entry_id}_load_plan"
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                entity.domain == "sensor"
                and entity.platform == DOMAIN
                and entity.unique_id == legacy_id
            ):
                registry.async_remove(entity.entity_id)
        hass.config_entries.async_update_entry(entry, version=2, minor_version=1)
    return True
