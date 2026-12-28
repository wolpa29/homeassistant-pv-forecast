"""One validated configuration for the setup flow, cache and runtime."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry

from . import const as c
from .pv.forecast import PvForecastConfig


def model_path(value: str) -> Path:
    if value == c.SAMPLE_MODEL:
        return Path(__file__).parent / "models" / "default"
    return Path(value)


def settings(entry: ConfigEntry) -> dict[str, Any]:
    # Old entries have a manually triggered weather automation.
    return {
        c.CONF_SAFE_FORECAST_FACTOR: c.DEFAULT_SAFE_FORECAST_FACTOR,
        c.CONF_REFRESH: 0,
        c.CONF_PEAK: 0,
        **entry.data,
        **entry.options,
    }


def forecast_config(values: dict) -> PvForecastConfig:
    return PvForecastConfig(
        model_dir=model_path(values[c.CONF_MODEL_DIR]),
        latitude=float(values[c.CONF_LATITUDE]),
        longitude=float(values[c.CONF_LONGITUDE]),
        timezone=values[c.CONF_TIMEZONE],
        panel_azimuth_deg=float(values[c.CONF_PANEL_AZIMUTH_DEG]),
        panel_tilt_deg=float(values[c.CONF_PANEL_TILT_DEG]),
        forecast_days=int(values[c.CONF_FORECAST_DAYS]),
        safe_forecast_factor=float(values[c.CONF_SAFE_FORECAST_FACTOR]),
        secondary_forecast_model=values[c.CONF_SECONDARY_FORECAST_MODEL],
    )


def digest(data: object) -> str:
    """Compare local cache settings without storing coordinates or paths."""
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, default=str).encode()
    ).hexdigest()
