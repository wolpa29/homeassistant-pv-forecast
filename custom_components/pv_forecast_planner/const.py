# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Constants for PV Forecast."""

from __future__ import annotations

DOMAIN = "pv_forecast_planner"

DEFAULT_NAME = "PV Forecast"
DEFAULT_ARRAY_NAME = "PV 1"
CONF_ARRAY_NAME = "array_name"
SUBENTRY_ARRAY = "array"
DEFAULT_FORECAST_DAYS = 2
DEFAULT_SECONDARY_FORECAST_MODEL = "icon_eu"

CONF_FORECAST_DAYS = "forecast_days"
CONF_LATITUDE = "latitude"
CONF_LONGITUDE = "longitude"
CONF_MODEL_DIR = "model_dir"
CONF_PANEL_AZIMUTH_DEG = "panel_azimuth_deg"
CONF_PANEL_TILT_DEG = "panel_tilt_deg"
CONF_SECONDARY_FORECAST_MODEL = "secondary_forecast_model"
CONF_TIMEZONE = "timezone"

SERVICE_UPDATE_FORECAST = "update_forecast"
SAMPLE_MODEL = "@bundled"
ADAPTIVE_MODEL = "@adaptive"
CONF_PRODUCTION = "production_entity"
CONF_INFLUX_ENTRY = "influx_entry_id"
CONF_INVERTER = "inverter_limit_w"
CONF_REFRESH = "refresh_hours"
CONF_PEAK = "system_peak_w"
CONF_SECOND_PEAK = "second_peak_w"
CONF_SECOND_AZIMUTH = "second_azimuth_deg"
CONF_SECOND_TILT = "second_tilt_deg"
