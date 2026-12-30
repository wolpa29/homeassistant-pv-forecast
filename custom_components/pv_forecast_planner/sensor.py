# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Small forecast entities with backwards-compatible live attributes."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN
from .coordinator import PvEntry, PvForecastCoordinator
from .settings import production_statistics_missing

PARALLEL_UPDATES = 0
POWER = {
    "forecast_power": "power",
    "peak_power": "peak",
}
ENERGY = {
    "energy_today_remaining": "today",
    "energy_tomorrow": "tomorrow",
    "energy_next_24h": "next_24h",
}
FIELDS = POWER | ENERGY | {"peak_time": "peak_time"}
DESCRIPTIONS = (
    *(
        SensorEntityDescription(
            key=k,
            translation_key=k,
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=0,
        )
        for k in POWER
    ),
    *(
        SensorEntityDescription(
            key=k,
            translation_key=k,
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=2,
        )
        for k in ENERGY
    ),
    SensorEntityDescription(
        key="peak_time",
        translation_key="peak_time",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    SensorEntityDescription(
        key="forecast_status",
        translation_key="forecast_status",
        device_class=SensorDeviceClass.ENUM,
        options=["missing", "fresh", "cached", "partial", "expired", "error"],
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="last_forecast",
        translation_key="last_forecast",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PvEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    # The original device and unique IDs always represent the whole site.
    async_add_entities(ForecastSensor(entry, d) for d in DESCRIPTIONS)
    target = entry.runtime_data
    if len(target.arrays) == 1:
        # HA clears deleted subentries. The primary array belongs to the site
        # itself and no longer needs duplicate sensors after the last removal.
        registry = er.async_get(hass)
        for desc in DESCRIPTIONS:
            uid = f"{entry.entry_id}_primary_{desc.key}"
            if entity_id := registry.async_get_entity_id("sensor", DOMAIN, uid):
                registry.async_remove(entity_id)
        devices = dr.async_get(hass)
        if device := devices.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_primary"), entry.entry_id
        ):
            devices.async_remove_device(device.id)
        return
    for key in target.arrays:
        async_add_entities(
            [ForecastSensor(entry, d, key) for d in DESCRIPTIONS],
            config_subentry_id=None if key == "primary" else key,
        )


class ForecastSensor(CoordinatorEntity[PvForecastCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset(
        {"forecast", "forecast_format", "production_entities"}
    )

    def __init__(
        self,
        entry: PvEntry,
        description: SensorEntityDescription,
        array_id: str = "total",
    ):
        super().__init__(entry.runtime_data, context=description.key)
        self.entity_description = description
        self.key = description.key
        self._array_id = array_id
        self._site_id = entry.entry_id
        is_site = array_id == "total"
        if is_site and self.key == "forecast_power":
            self._attr_translation_key = "site_forecast_power"
        self._source = (
            self.coordinator.site if is_site else self.coordinator.arrays[array_id]
        )
        device_id = entry.entry_id if is_site else f"{entry.entry_id}_{array_id}"
        self._attr_unique_id = f"{device_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title if is_site else self._source.name,
            manufacturer=DEFAULT_NAME,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def suggested_object_id(self):
        # Preserve the original default entity IDs after clarifying the label.
        return "power" if self.key == "forecast_power" else super().suggested_object_id

    @property
    def available(self):
        # A failed weather request must not hide a valid curve.
        return self.key not in FIELDS or self._source.view is not None

    @property
    def native_value(self):
        target = self._source
        match self.key:
            case "forecast_status":
                return target.status
            case "last_forecast":
                return target.data.generated_at if target.data else None
        if not target.view:
            return None
        value = getattr(target.view, FIELDS[self.key])
        if value is not None and self.key in POWER:
            return round(value, 1)
        return value

    @property
    def extra_state_attributes(self):
        target = self._source
        if self.key != "forecast_power":
            return None
        meters = self.coordinator.production
        ids = (
            list(meters.values())
            if self._array_id == "total"
            else [meters[self._array_id]]
        )
        metadata = {
            "production_entities": ids if all(ids) else [],
            **self.coordinator.learning.metadata(self._array_id),
            "pv_site_id": self._site_id,
            "pv_array_id": self._array_id,
            "pv_array_name": target.name
            if self._array_id != "total"
            else self.coordinator.entry.title,
            "pv_array_count": len(self.coordinator.arrays),
            "forecast_format": [
                "datetime",
                "pv_power_w",
            ],
        }
        if any(production_statistics_missing(self.hass, meter) for meter in ids):
            metadata["production_statistics_missing"] = True
        if not (view := target.view):
            return metadata

        def kwh(value):
            return round(value, 3) if value is not None else None

        return {
            "generated_at": target.data.generated_at.isoformat(),
            "current_slot": view.current_slot.isoformat(),
            "valid_until": view.end.isoformat(),
            "expires_at": target.expires_at.isoformat(),
            "status": target.status,
            "total_energy_kwh": round(view.remaining, 3),
            "today_remaining_kwh": kwh(view.today),
            "tomorrow_kwh": kwh(view.tomorrow),
            "next_24h_kwh": kwh(view.next_24h),
            "peak_today_w": round(view.peak, 1) if view.peak is not None else None,
            "peak_today_time": view.peak_time.isoformat() if view.peak_time else None,
            "interval_minutes": 15,
            **metadata,
            "forecast": target.series,
        }
