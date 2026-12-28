"""Small forecast entities with backwards-compatible live attributes."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PvEntry, PvForecastCoordinator

PARALLEL_UPDATES = 0
POWER = {
    "forecast_power": "power",
    "safe_forecast_power": "safe_power",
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
    async_add_entities(ForecastSensor(entry, d) for d in DESCRIPTIONS)


class ForecastSensor(CoordinatorEntity[PvForecastCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"forecast", "forecast_format"})

    def __init__(self, entry: PvEntry, description: SensorEntityDescription):
        super().__init__(entry.runtime_data, context=description.key)
        self.entity_description = description
        self.key = description.key
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="PV Forecast Planner",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self):
        # A failed weather request must not hide a valid curve.
        return self.key not in FIELDS or self.coordinator.view is not None

    @property
    def native_value(self):
        target = self.coordinator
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
        target = self.coordinator
        if self.key not in ("forecast_power", "safe_forecast_power") or not (
            view := target.view
        ):
            return None
        safe = self.key == "safe_forecast_power"
        factor = target.config.safe_forecast_factor if safe else 1

        def kwh(value):
            return round(value * factor, 3) if value is not None else None

        return {
            "generated_at": target.data.generated_at.isoformat(),
            "current_slot": view.current_slot.isoformat(),
            "valid_until": view.end.isoformat(),
            "expires_at": target.expires_at.isoformat(),
            "status": target.status,
            "total_energy_kwh": round(
                view.safe_remaining if safe else view.remaining, 3
            ),
            "today_remaining_kwh": kwh(view.today),
            "tomorrow_kwh": kwh(view.tomorrow),
            "next_24h_kwh": kwh(view.next_24h),
            "peak_today_w": round(view.peak * factor, 1)
            if view.peak is not None
            else None,
            "peak_today_time": view.peak_time.isoformat()
            if view.peak_time and factor > 0
            else None,
            "interval_minutes": 15,
            "forecast_format": [
                "datetime",
                "safe_pv_power_w" if safe else "pv_power_w",
            ],
            "forecast": target.series[int(safe)],
        }
