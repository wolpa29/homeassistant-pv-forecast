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
    series: tuple[list, list] = field(default_factory=lambda: ([], []))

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
        if not curve:
            self.series = ([], [])
            return
        self.series = tuple(
            [
                [p.timestamp.isoformat(), round(getattr(p, key), 1)]
                for p in curve.forecast_points
            ]
            for key in ("pv_power_w", "safe_pv_power_w")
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
            if values[c.CONF_MODEL_DIR] == c.SAMPLE_MODEL
            else 0,
        )

    arrays = {
        "primary": array(
            "primary", cfg.get(c.CONF_ARRAY_NAME, c.DEFAULT_ARRAY_NAME), cfg
        )
    }
    for sub in entry.subentries.values():
        if sub.subentry_type == c.SUBENTRY_ARRAY:
            arrays[sub.subentry_id] = array(
                sub.subentry_id, sub.title, {**cfg, **sub.data}
            )
    return arrays
