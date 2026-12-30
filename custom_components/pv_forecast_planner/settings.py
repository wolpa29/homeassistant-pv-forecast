# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""One validated configuration for the setup flow, cache and runtime."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from homeassistant.components.sensor import ATTR_STATE_CLASS, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.recorder import get_instance

from . import const as c
from .pv.forecast import PvForecastConfig


def production_statistics_missing(hass: HomeAssistant, entity_id: str) -> bool:
    """Flag known recording problems without querying the database on every render."""
    if not entity_id:
        return False
    try:
        recorder = get_instance(hass)
    except KeyError:
        return True
    if not recorder.recording or (
        recorder.entity_filter and not recorder.entity_filter(entity_id)
    ):
        return True
    state = hass.states.get(entity_id)
    state_class = state.attributes.get(ATTR_STATE_CLASS) if state else None
    if state_class is None:
        entry = er.async_get(hass).async_get(entity_id)
        if entry and entry.capabilities:
            state_class = entry.capabilities.get(ATTR_STATE_CLASS)
    return state_class != SensorStateClass.MEASUREMENT


def model_path(value: str) -> Path:
    if value == c.SAMPLE_MODEL:
        return Path(__file__).parent / "models" / "default"
    return Path(value)


def settings(entry: ConfigEntry) -> dict[str, Any]:
    # Old entries have a manually triggered weather automation.
    values = {
        c.CONF_REFRESH: 0,
        c.CONF_PEAK: 0,
        **entry.data,
        **entry.options,
    }
    # Only the interval reader needs the connection. Keep credentials out of
    # the general site settings used by the coordinator, arrays and forms.
    values.pop(c.CONF_INFLUX, None)
    return values


def forecast_config(values: dict) -> PvForecastConfig:
    return PvForecastConfig(
        model_dir=model_path(values[c.CONF_MODEL_DIR]),
        latitude=float(values[c.CONF_LATITUDE]),
        longitude=float(values[c.CONF_LONGITUDE]),
        timezone=values[c.CONF_TIMEZONE],
        panel_azimuth_deg=float(values[c.CONF_PANEL_AZIMUTH_DEG]),
        panel_tilt_deg=float(values[c.CONF_PANEL_TILT_DEG]),
        forecast_days=int(values[c.CONF_FORECAST_DAYS]),
        secondary_forecast_model=values[c.CONF_SECONDARY_FORECAST_MODEL],
    )


def digest(data: object) -> str:
    """Compare local cache settings without storing coordinates or paths."""
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, default=str).encode()
    ).hexdigest()
