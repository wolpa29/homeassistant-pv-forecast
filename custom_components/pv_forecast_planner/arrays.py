# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""One independently validated source curve for each physical PV array."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, tzinfo

from homeassistant.config_entries import ConfigEntry

from . import const as c
from .pv.forecast import PvForecastConfig, PvForecastResult
from .settings import forecast_config
from .timeline import MAX_AGE, Window, window


@dataclass(slots=True)
class Projection:
    """Live view of one array or the combined site."""

    array_id: str
    name: str
    config: PvForecastConfig
    peak: float = 0
    data: PvForecastResult | None = None
    view: Window | None = None
    fingerprint: str | None = None
    cached: bool = False
    failed: bool = False
    model_error: bool = False
    expires_at: datetime | None = None
    series: list[list] = field(default_factory=list)

    @property
    def status(self) -> str:
        if not self.view:
            if self.failed or self.model_error:
                return "error"
            return "expired" if self.data else "missing"
        if self.failed or self.cached or self.model_error:
            return "cached"
        return "partial" if self.view.partial else "fresh"

    def set_curve(self, curve: PvForecastResult | None) -> None:
        self.data = curve
        self.series = (
            [
                [p.timestamp.isoformat(), round(p.pv_power_w, 1)]
                for p in curve.forecast_points
            ]
            if curve
            else []
        )

    def project(self, now: datetime, zone: tzinfo) -> None:
        self.view = window(self.data, now, zone, self.config.forecast_days)
        self.expires_at = (
            min(self.view.end, self.data.generated_at + MAX_AGE)
            if self.view and self.data
            else None
        )


def site_arrays(entry: ConfigEntry, cfg: dict) -> dict[str, Projection]:
    """Share site settings but never inherit another array's geometry or size."""

    def array(key: str, label: str, values: dict) -> Projection:
        return Projection(
            key,
            label,
            forecast_config(values),
            float(values[c.CONF_PEAK])
            if values[c.CONF_MODEL_DIR] in (c.SAMPLE_MODEL, c.ADAPTIVE_MODEL)
            else 0,
        )

    arrays = {
        "primary": array(
            "primary", cfg.get(c.CONF_ARRAY_NAME, c.DEFAULT_ARRAY_NAME), cfg
        )
    }
    site = {
        field: cfg[field]
        for field in (
            c.CONF_LATITUDE,
            c.CONF_LONGITUDE,
            c.CONF_TIMEZONE,
            c.CONF_FORECAST_DAYS,
            c.CONF_SECONDARY_FORECAST_MODEL,
        )
    }
    for sub in entry.subentries.values():
        if sub.subentry_type == c.SUBENTRY_ARRAY:
            arrays[sub.subentry_id] = array(
                sub.subentry_id, sub.title, {**sub.data, **site}
            )
    return arrays
