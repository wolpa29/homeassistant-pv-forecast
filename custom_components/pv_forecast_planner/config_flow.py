"""PV site, model setup and forecast options."""

from __future__ import annotations

import math
import re
from typing import Any

import probatio as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector as sel
from homeassistant.util import dt as dt_util

from . import const as c
from .const import DOMAIN
from .pv.forecast import validate_model
from .settings import model_path, settings


class _Number(sel.NumberSelector):
    def __call__(self, data):
        n = super().__call__(data)
        step = self.config["step"]
        if not math.isfinite(n) or (step >= 1 and n % step):
            raise vol.Invalid("Invalid value or step")
        return int(n) if step >= 1 else n


def _num(low, high, step=1, unit=None, *, slider=False):
    cfg = {"min": low, "max": high, "step": step, "mode": "slider" if slider else "box"}
    if unit:
        cfg["unit_of_measurement"] = unit
    return _Number(cfg)


def _choice(key, options):
    return sel.SelectSelector(
        {"options": options, "translation_key": key, "mode": "list"}
    )


def _site_schema(defaults: dict, *, initial: bool) -> vol.Schema:
    fields = {}
    if initial:
        fields[vol.Required(CONF_NAME, default=defaults[CONF_NAME])] = (
            sel.TextSelector()
        )
    fields.update(
        {
            vol.Required(
                "location", default={k: defaults[k] for k in ("latitude", "longitude")}
            ): sel.LocationSelector({"radius": False}),
            vol.Required(
                c.CONF_TIMEZONE, default=defaults[c.CONF_TIMEZONE]
            ): sel.TextSelector(),
            vol.Required(
                c.CONF_PANEL_AZIMUTH_DEG, default=defaults[c.CONF_PANEL_AZIMUTH_DEG]
            ): _num(0, 360, 0.1, "°"),
            vol.Required(
                c.CONF_PANEL_TILT_DEG, default=defaults[c.CONF_PANEL_TILT_DEG]
            ): _num(0, 90, 0.1, "°"),
            vol.Required(
                "model_source",
                default="example"
                if defaults[c.CONF_MODEL_DIR] == c.SAMPLE_MODEL
                else "local",
            ): _choice("model_source", ["example", "local"]),
        }
    )
    return vol.Schema(fields)


def _forecast_schema(defaults: dict) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                c.CONF_FORECAST_DAYS, default=defaults[c.CONF_FORECAST_DAYS]
            ): _num(1, 7, slider=True),
            vol.Required(
                c.CONF_SAFE_FORECAST_FACTOR,
                default=defaults[c.CONF_SAFE_FORECAST_FACTOR],
            ): _num(0, 1, 0.01, slider=True),
            vol.Required(c.CONF_REFRESH, default=defaults[c.CONF_REFRESH]): _num(
                0, 24, 1, "h"
            ),
            vol.Required(
                c.CONF_SECONDARY_FORECAST_MODEL,
                default=defaults[c.CONF_SECONDARY_FORECAST_MODEL],
            ): sel.SelectSelector(
                {
                    "options": [
                        "icon_eu",
                        "icon_global",
                        "ecmwf_ifs025",
                        "gfs_global",
                        "best_match",
                    ],
                    "custom_value": True,
                    "mode": "dropdown",
                }
            ),
        }
    )


def _forecast_errors(data):
    if not re.fullmatch(r"[a-z0-9_]{2,60}", data[c.CONF_SECONDARY_FORECAST_MODEL]):
        return {c.CONF_SECONDARY_FORECAST_MODEL: "invalid_model_name"}
    return {}


class _SiteFlow:
    """Shared site and model validation for setup and later changes."""

    _initial = False
    _draft: dict[str, Any]

    async def _site(self, step_id, user_input, defaults):
        errors = {}
        if user_input is not None:
            data = dict(user_input)
            location = data.pop("location")
            data.update(location)
            if not all(
                math.isfinite(data[key])
                for key in (
                    "latitude",
                    "longitude",
                    c.CONF_PANEL_AZIMUTH_DEG,
                    c.CONF_PANEL_TILT_DEG,
                )
            ):
                errors["base"] = "invalid_geometry"
            if self._initial and not data[CONF_NAME].strip():
                errors[CONF_NAME] = "invalid_name"
            if not await dt_util.async_get_time_zone(data[c.CONF_TIMEZONE]):
                errors[c.CONF_TIMEZONE] = "invalid_timezone"
            if not errors:
                self._draft = {**defaults, **data}
                return await self.async_step_model()
        return self.async_show_form(
            step_id=step_id,
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                _site_schema(defaults, initial=self._initial), user_input
            ),
        )

    async def async_step_model(self, user_input=None):
        sample = self._draft["model_source"] == "example"
        errors = {}
        if user_input is not None:
            path = c.SAMPLE_MODEL if sample else user_input[c.CONF_MODEL_DIR].strip()
            if not sample and not model_path(path).is_absolute():
                errors[c.CONF_MODEL_DIR] = "absolute_path"
            else:
                try:
                    await self.hass.async_add_executor_job(
                        validate_model, model_path(path)
                    )
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    errors["base"] = "invalid_model"
            if not errors:
                self._draft.pop("model_source")
                self._draft[c.CONF_MODEL_DIR] = path
                self._draft[c.CONF_PEAK] = user_input.get(c.CONF_PEAK, 0)
                if self._initial:
                    return await self.async_step_forecast()
                return self.async_create_entry(title="", data=self._draft)
        if sample:
            fields = {
                vol.Required(
                    c.CONF_PEAK, default=self._draft.get(c.CONF_PEAK) or 8960
                ): _num(1, 1000000, 1, "W")
            }
        else:
            path = self._draft[c.CONF_MODEL_DIR]
            if path == c.SAMPLE_MODEL:
                path = self.hass.config.path(DOMAIN, "models", "default")
            fields = {vol.Required(c.CONF_MODEL_DIR, default=path): sel.TextSelector()}
        return self.async_show_form(
            step_id="model",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), user_input
            ),
            errors=errors,
        )


class PvForecastPlannerConfigFlow(_SiteFlow, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2
    _initial = True

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return ForecastOptions()

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        defaults = {
            CONF_NAME: c.DEFAULT_NAME,
            c.CONF_MODEL_DIR: c.SAMPLE_MODEL,
            "latitude": self.hass.config.latitude,
            "longitude": self.hass.config.longitude,
            c.CONF_TIMEZONE: self.hass.config.time_zone,
            c.CONF_PANEL_AZIMUTH_DEG: c.DEFAULT_PANEL_AZIMUTH_DEG,
            c.CONF_PANEL_TILT_DEG: c.DEFAULT_PANEL_TILT_DEG,
            c.CONF_REFRESH: 3,
            c.CONF_FORECAST_DAYS: c.DEFAULT_FORECAST_DAYS,
            c.CONF_SAFE_FORECAST_FACTOR: c.DEFAULT_SAFE_FORECAST_FACTOR,
            c.CONF_SECONDARY_FORECAST_MODEL: c.DEFAULT_SECONDARY_FORECAST_MODEL,
        }
        return await self._site("user", user_input, defaults)

    async def async_step_forecast(self, user_input=None) -> ConfigFlowResult:
        errors = _forecast_errors(user_input) if user_input else {}
        if user_input and not errors:
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=self._draft[CONF_NAME].strip(), data={**self._draft, **user_input}
            )
        return self.async_show_form(
            step_id="forecast",
            data_schema=self.add_suggested_values_to_schema(
                _forecast_schema(self._draft), user_input
            ),
            errors=errors,
        )


class ForecastOptions(_SiteFlow, config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["forecast", "site"])

    async def async_step_site(self, user_input=None):
        return await self._site("site", user_input, settings(self.config_entry))

    async def async_step_forecast(self, user_input=None):
        errors = _forecast_errors(user_input) if user_input else {}
        if user_input and not errors:
            return self.async_create_entry(
                title="", data={**self.config_entry.options, **user_input}
            )
        return self.async_show_form(
            step_id="forecast",
            data_schema=self.add_suggested_values_to_schema(
                _forecast_schema(settings(self.config_entry)), user_input
            ),
            errors=errors,
        )
