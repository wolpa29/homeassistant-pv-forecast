# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""PV site, model setup and forecast options."""

from __future__ import annotations

import math
import re
from typing import Any

import probatio as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_API_VERSION,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_URL,
    CONF_USERNAME,
    UnitOfPower,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector as sel
from homeassistant.util import dt as dt_util

from . import const as c
from .const import DOMAIN
from .influx import async_validate_influx
from .pv.forecast import validate_model
from .settings import model_path, production_statistics_missing, settings

_SOURCES = {c.ADAPTIVE_MODEL: "adaptive", c.SAMPLE_MODEL: "example"}
_POWER_UNITS = (UnitOfPower.WATT, UnitOfPower.KILO_WATT)
_SECOND_PLANE = "second_plane"
_PLANE_FIELDS = (c.CONF_SECOND_PEAK, c.CONF_SECOND_AZIMUTH, c.CONF_SECOND_TILT)
_ARRAY_OPTIONS = {
    c.CONF_PRODUCTION: "",
    c.CONF_INVERTER: 0,
    c.CONF_SECOND_PEAK: 0,
    c.CONF_SECOND_AZIMUTH: None,
    c.CONF_SECOND_TILT: None,
}


class _Number(sel.NumberSelector):
    def __call__(self, data):
        if isinstance(data, bool):
            raise vol.Invalid("Expected a number")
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


def _array_fields(defaults: dict) -> dict:
    """Each array owns its name, orientation, model and capacity."""
    # Only existing arrays supply angles. Zero is valid for north or a flat panel.
    azimuth = defaults.get(c.CONF_PANEL_AZIMUTH_DEG, vol.UNDEFINED)
    tilt = defaults.get(c.CONF_PANEL_TILT_DEG, vol.UNDEFINED)
    return {
        vol.Required(
            c.CONF_ARRAY_NAME, default=defaults[c.CONF_ARRAY_NAME]
        ): sel.TextSelector(),
        vol.Required(c.CONF_PANEL_AZIMUTH_DEG, default=azimuth): _num(0, 360, 0.1, "°"),
        vol.Required(c.CONF_PANEL_TILT_DEG, default=tilt): _num(0, 90, 0.1, "°"),
        vol.Required(
            "model_source",
            default=_SOURCES.get(defaults[c.CONF_MODEL_DIR], "local"),
        ): _choice("model_source", ["adaptive", "example", "local"]),
    }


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
            **_array_fields(defaults),
        }
    )
    return vol.Schema(fields)


def _name_errors(name, entry, *, primary=False, editing=None):
    """Compare friendly names, leaving the subentry ID stable on rename."""
    if not name.strip():
        return {c.CONF_ARRAY_NAME: "invalid_name"}
    if entry is None:
        return {}
    others = [
        item.title
        for item in entry.get_subentries_of_type(c.SUBENTRY_ARRAY)
        if item.subentry_id != editing
    ]
    if not primary:
        others.append(settings(entry).get(c.CONF_ARRAY_NAME, c.DEFAULT_ARRAY_NAME))
    if any(other.strip().casefold() == name.strip().casefold() for other in others):
        return {c.CONF_ARRAY_NAME: "duplicate_name"}
    return {}


def _forecast_schema(defaults: dict) -> vol.Schema:
    fields = {
        vol.Required(
            c.CONF_FORECAST_DAYS, default=defaults[c.CONF_FORECAST_DAYS]
        ): _num(1, 7, slider=True),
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
    return vol.Schema(fields)


def _forecast_errors(data):
    if not re.fullmatch(r"[a-z0-9_]{2,60}", data[c.CONF_SECONDARY_FORECAST_MODEL]):
        return {c.CONF_SECONDARY_FORECAST_MODEL: "invalid_model_name"}
    return {}


class _ModelFlow:
    """Validate the model and optional production meter before saving an array."""

    _draft: dict[str, Any]
    _pending_model: dict[str, Any] | None = None

    def _production_error(self, data: dict) -> str | None:
        """Check the actual state or registry as selectors only filter the UI."""
        registry = er.async_get(self.hass)
        meter = er.async_resolve_entity_id(registry, data[c.CONF_PRODUCTION])
        if not meter or not meter.startswith("sensor."):
            return "invalid_production"
        record = registry.async_get(meter)
        if record and (record.disabled or record.platform == DOMAIN):
            return "invalid_production"
        state = self.hass.states.get(meter)
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None
        if unit is None and record:
            unit = record.unit_of_measurement
        if unit not in _POWER_UNITS:
            return "invalid_production"
        if meter in self._used_meters():
            return "duplicate_production"
        data[c.CONF_PRODUCTION] = meter
        return None

    async def async_step_model(self, user_input=None):
        return await self._model(user_input, check_statistics=True)

    async def async_step_statistics(self, user_input=None):
        """A missing statistic is a warning. A live reading can still be useful."""
        return self.async_show_menu(
            step_id="statistics",
            menu_options=["model", "keep_sensor"],
            description_placeholders={
                "entity_id": self._pending_model[c.CONF_PRODUCTION]
            },
        )

    async def async_step_keep_sensor(self, user_input=None):
        # Revalidate in case another array claimed the sensor while the menu was open.
        return await self._model(self._pending_model, check_statistics=False)

    async def _model(self, user_input, *, check_statistics):
        source = self._draft["model_source"]
        adaptive = source == "adaptive"
        suggestions = user_input if user_input is not None else self._pending_model
        self._pending_model = None
        errors = {}
        if user_input is not None:
            plane = user_input.get(_SECOND_PLANE, {})
            if adaptive:
                path = c.ADAPTIVE_MODEL
                if plane:
                    if not all(key in plane for key in _PLANE_FIELDS):
                        errors["base"] = "incomplete_second_plane"
                    elif plane[c.CONF_SECOND_PEAK] >= user_input[c.CONF_PEAK]:
                        errors["base"] = "invalid_second_peak"
            elif source == "example":
                path = c.SAMPLE_MODEL
            else:
                path = user_input[c.CONF_MODEL_DIR].strip()
            if source == "local" and (
                path in _SOURCES or not model_path(path).is_absolute()
            ):
                errors[c.CONF_MODEL_DIR] = "absolute_path"
            elif not adaptive:
                try:
                    await self.hass.async_add_executor_job(
                        validate_model, model_path(path)
                    )
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    errors["base"] = "invalid_model"
            # Another array may have claimed this meter during model validation.
            if user_input.get(c.CONF_PRODUCTION) and (
                error := self._production_error(user_input)
            ):
                errors[c.CONF_PRODUCTION] = error
            if not errors:
                if (
                    check_statistics
                    and (meter := user_input.get(c.CONF_PRODUCTION))
                    and production_statistics_missing(self.hass, meter)
                ):
                    self._pending_model = user_input
                    return await self.async_step_statistics()
                self._draft.pop("model_source")
                for key in _ARRAY_OPTIONS:
                    self._draft.pop(key, None)
                self._draft.update(user_input)
                # The UI groups the second surface. Stored values remain per-array.
                self._draft.update(self._draft.pop(_SECOND_PLANE, {}))
                self._draft[c.CONF_MODEL_DIR] = path
                self._draft[c.CONF_PEAK] = user_input.get(c.CONF_PEAK, 0)
                return await self._finish_model()
        if source != "local":
            peak = self._draft.get(c.CONF_PEAK)
            field = (
                vol.Required(c.CONF_PEAK, default=peak)
                if peak
                else vol.Required(c.CONF_PEAK)
            )
            fields = {field: _num(1, 1000000, 1, "W")}
            if adaptive:
                fields[
                    vol.Required(
                        c.CONF_INVERTER, default=self._draft.get(c.CONF_INVERTER, 0)
                    )
                ] = _num(0, 1000000, 1, "W")
        else:
            path = self._draft[c.CONF_MODEL_DIR]
            if path in _SOURCES:
                path = self.hass.config.path(DOMAIN, "models", "default")
            fields = {vol.Required(c.CONF_MODEL_DIR, default=path): sel.TextSelector()}
        fields[vol.Optional(c.CONF_PRODUCTION)] = sel.EntitySelector(
            {"filter": {"domain": "sensor", "unit_of_measurement": list(_POWER_UNITS)}}
        )
        # A suggested value can be removed. A schema default would silently
        # put the old sensor back when the field is cleared.
        if suggestions is None:
            suggestions = {}
            if meter := self._draft.get(c.CONF_PRODUCTION):
                suggestions[c.CONF_PRODUCTION] = meter
            if adaptive and self._draft.get(c.CONF_SECOND_PEAK):
                suggestions[_SECOND_PLANE] = {k: self._draft[k] for k in _PLANE_FIELDS}
        if adaptive:
            fields[vol.Optional(_SECOND_PLANE)] = section(
                vol.Schema(
                    {
                        vol.Optional(c.CONF_SECOND_PEAK): _num(1, 999999, 1, "W"),
                        vol.Optional(c.CONF_SECOND_AZIMUTH): _num(0, 360, 0.1, "°"),
                        vol.Optional(c.CONF_SECOND_TILT): _num(0, 90, 0.1, "°"),
                    }
                ),
                {"collapsed": not suggestions.get(_SECOND_PLANE)},
            )
        return self.async_show_form(
            step_id="model",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), suggestions
            ),
            errors=errors,
        )


class _SiteFlow(_ModelFlow):
    """Site settings include the first array, also for existing installations."""

    _initial = False

    def _used_meters(self):
        if self._initial:
            return set()
        return {
            sub.data.get(c.CONF_PRODUCTION)
            for sub in self.config_entry.get_subentries_of_type(c.SUBENTRY_ARRAY)
        }

    async def _site(self, step_id, user_input, defaults):
        errors = {}
        if user_input is not None:
            data = dict(user_input)
            location = data.pop("location")
            data.update(location)
            data[c.CONF_ARRAY_NAME] = data[c.CONF_ARRAY_NAME].strip()
            errors = _name_errors(
                data[c.CONF_ARRAY_NAME],
                None if self._initial else self.config_entry,
                primary=True,
            )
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
                self._site_input = user_input
                self._draft = {
                    c.CONF_MODEL_DIR: defaults[c.CONF_MODEL_DIR],
                    c.CONF_PEAK: defaults[c.CONF_PEAK],
                    **{k: defaults[k] for k in _ARRAY_OPTIONS if k in defaults},
                    **data,
                }
                return await self.async_step_model()
        return self.async_show_form(
            step_id=step_id,
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                _site_schema(defaults, initial=self._initial), user_input
            ),
        )

    async def _finish_model(self):
        if self._initial:
            return await self.async_step_forecast()
        # A second user might have added an array while the model was validated.
        if _name_errors(
            self._draft[c.CONF_ARRAY_NAME], self.config_entry, primary=True
        ):
            return await self.async_step_site(self._site_input)
        # Options override entry data. An explicit empty value prevents a
        # cleared original sensor from reappearing after reload.
        current = settings(self.config_entry)
        for key, reset in _ARRAY_OPTIONS.items():
            if key in current:
                self._draft.setdefault(key, reset)
        # Save only the fields edited here and preserve concurrent schedule edits.
        return self.async_create_entry(
            title="", data={**self.config_entry.options, **self._draft}
        )

    async def async_step_forecast(self, user_input=None) -> ConfigFlowResult:
        """Share weather and refresh settings across all arrays."""
        defaults = (
            {
                c.CONF_REFRESH: 3,
                c.CONF_FORECAST_DAYS: c.DEFAULT_FORECAST_DAYS,
                c.CONF_SECONDARY_FORECAST_MODEL: c.DEFAULT_SECONDARY_FORECAST_MODEL,
            }
            if self._initial
            else settings(self.config_entry)
        )
        errors = _forecast_errors(user_input) if user_input else {}
        if user_input and not errors:
            if self._initial:
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=self._draft[CONF_NAME].strip(),
                    data={**self._draft, **user_input},
                )
            return self.async_create_entry(
                title="", data={**self.config_entry.options, **user_input}
            )
        return self.async_show_form(
            step_id="forecast",
            data_schema=self.add_suggested_values_to_schema(
                _forecast_schema(defaults), user_input
            ),
            errors=errors,
        )


class PvForecastConfigFlow(_SiteFlow, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2
    MINOR_VERSION = 3
    _initial = True

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {c.SUBENTRY_ARRAY: ArrayFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return ForecastOptions()

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        defaults = {
            CONF_NAME: c.DEFAULT_NAME,
            c.CONF_ARRAY_NAME: c.DEFAULT_ARRAY_NAME,
            c.CONF_MODEL_DIR: c.ADAPTIVE_MODEL,
            c.CONF_PEAK: 0,
            "latitude": self.hass.config.latitude,
            "longitude": self.hass.config.longitude,
            c.CONF_TIMEZONE: self.hass.config.time_zone,
        }
        return await self._site("user", user_input, defaults)


class ForecastOptions(_SiteFlow, config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        return self.async_show_menu(
            step_id="init", menu_options=["forecast", "site", "influx"]
        )

    async def async_step_influx(self, user_input=None):
        """Recorder works on its own. Only an explicit opt-in adds a connection."""
        if user_input is not None:
            match user_input["influx_source"]:
                case "v1":
                    return await self.async_step_influx_v1()
                case "v2":
                    return await self.async_step_influx_v2()
            options = dict(self.config_entry.options)
            options.pop(c.CONF_INFLUX, None)
            return self.async_create_entry(title="", data=options)

        saved = self.config_entry.options.get(c.CONF_INFLUX, {})
        source = {"1": "v1", "2": "v2"}.get(saved.get(CONF_API_VERSION), "recorder")
        return self.async_show_form(
            step_id="influx",
            data_schema=vol.Schema(
                {
                    vol.Required("influx_source", default=source): _choice(
                        "influx_source", ["recorder", "v1", "v2"]
                    )
                }
            ),
        )

    async def async_step_influx_v1(self, user_input=None):
        return await self._influx_connection("1", user_input)

    async def async_step_influx_v2(self, user_input=None):
        return await self._influx_connection("2", user_input)

    async def _influx_connection(self, version, user_input):
        """Require a fresh secret on every edit, including changes to the URL."""
        secret = CONF_PASSWORD if version == "1" else CONF_TOKEN
        fields = ("database", CONF_USERNAME) if version == "1" else ("org", "bucket")
        errors = {}
        if user_input is not None:
            config = {k: v.strip() for k, v in user_input.items() if k != secret}
            config[CONF_API_VERSION] = version
            config[secret] = user_input[secret]
            error = await async_validate_influx(self.hass, config)
            if error is None:
                return self.async_create_entry(
                    title="", data={**self.config_entry.options, c.CONF_INFLUX: config}
                )
            errors["base"] = error
            previous = user_input
        else:
            previous = self.config_entry.options.get(c.CONF_INFLUX, {})
            if previous.get(CONF_API_VERSION) != version:
                previous = {}

        # Suggest only non-secret fields. An invalid URL could embed credentials.
        suggested = {
            k: previous[k] for k in (CONF_URL, *fields, "measurement") if k in previous
        }
        if errors.get("base") == "invalid_url":
            suggested.pop(CONF_URL, None)
        schema = vol.Schema(
            {
                vol.Required(CONF_URL): sel.TextSelector(
                    {"type": sel.TextSelectorType.URL}
                ),
                **{vol.Required(key): sel.TextSelector() for key in fields},
                vol.Required(vol.Secret(secret)): sel.TextSelector(
                    {"type": sel.TextSelectorType.PASSWORD, "autocomplete": "off"}
                ),
                vol.Optional("measurement"): sel.TextSelector(),
                vol.Optional(
                    "unit_column", default=previous.get("unit_column", "none")
                ): _choice(
                    "unit_column",
                    ["none", "unit_of_measurement", "unit_of_measurement_str"],
                ),
            }
        )
        return self.async_show_form(
            step_id=f"influx_v{version}",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    async def async_step_site(self, user_input=None):
        defaults = {
            c.CONF_ARRAY_NAME: c.DEFAULT_ARRAY_NAME,
            **settings(self.config_entry),
        }
        return await self._site("site", user_input, defaults)


class ArrayFlow(_ModelFlow, config_entries.ConfigSubentryFlow):
    """Additional PV arrays inherit the site's weather and refresh settings."""

    def _used_meters(self):
        entry = self._get_entry()
        return {settings(entry).get(c.CONF_PRODUCTION)} | {
            sub.data.get(c.CONF_PRODUCTION)
            for sub in entry.get_subentries_of_type(c.SUBENTRY_ARRAY)
            if sub.subentry_id != self.context.get("subentry_id")
        }

    async def async_step_user(self, user_input=None):
        primary = settings(self._get_entry())[c.CONF_MODEL_DIR]
        return await self._array(
            "user",
            user_input,
            {
                c.CONF_ARRAY_NAME: "",
                c.CONF_MODEL_DIR: c.SAMPLE_MODEL
                if primary == c.SAMPLE_MODEL
                else c.ADAPTIVE_MODEL,
            },
        )

    async def async_step_reconfigure(self, user_input=None):
        if self._reconfigure_subentry_id not in self._get_entry().subentries:
            return self.async_abort(reason="array_removed")
        subentry = self._get_reconfigure_subentry()
        return await self._array(
            "reconfigure",
            user_input,
            {c.CONF_ARRAY_NAME: subentry.title, **subentry.data},
        )

    def _errors(self, name):
        return _name_errors(
            name, self._get_entry(), editing=self.context.get("subentry_id")
        )

    async def _array(self, step_id, user_input, defaults):
        errors = {}
        if user_input is not None:
            name = user_input[c.CONF_ARRAY_NAME].strip()
            errors = self._errors(name)
            if not errors:
                self._draft = {**defaults, **user_input, c.CONF_ARRAY_NAME: name}
                return await self.async_step_model()
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(_array_fields(defaults)), user_input
            ),
            errors=errors,
        )

    async def _finish_model(self):
        name = self._draft.pop(c.CONF_ARRAY_NAME)
        # Recheck uniqueness after the model validation yielded to the event loop.
        if errors := self._errors(name):
            return self.async_show_form(
                step_id=self.source,
                data_schema=vol.Schema(
                    _array_fields({**self._draft, c.CONF_ARRAY_NAME: name})
                ),
                errors=errors,
            )
        if self.source == config_entries.SOURCE_RECONFIGURE:
            entry = self._get_entry()
            if self._reconfigure_subentry_id not in entry.subentries:
                return self.async_abort(reason="array_removed")
            return self.async_update_and_abort(
                entry, self._get_reconfigure_subentry(), title=name, data=self._draft
            )
        return self.async_create_entry(title=name, data=self._draft)
