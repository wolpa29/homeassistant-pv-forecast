# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Coordinate weather requests and local time projections."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_utc_time_change
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import const as c
from .arrays import Projection, site_arrays
from .learning import Learning
from .overlay import Trace
from .pv.forecast import (
    PvForecastConfig,
    PvForecastResult,
    create_pv_forecast,
    get_model,
)
from .pv.model import model_fingerprint
from .settings import digest, settings
from .timeline import combine, decode, encode, validate_curve, window

_LOGGER = logging.getLogger(__name__)


def _fingerprint(config: PvForecastConfig, peak: float) -> str:
    return digest([2, asdict(config), peak, model_fingerprint(config.model_dir)])


def _calculate(
    config: PvForecastConfig, peak: float, now: datetime, weather_cache=None
):
    """Blocking I/O and numeric work stay entirely outside HA's event loop."""
    key = _fingerprint(config, peak)
    result = (
        create_pv_forecast(config, now=now, weather_cache=weather_cache)
        if weather_cache is not None
        else create_pv_forecast(config, now=now)
    )
    if peak > 0:
        model_peak = get_model(str(config.model_dir)).observed_peak_w
        scale = peak / model_peak
        result = replace(
            result,
            forecast_points=tuple(
                replace(
                    p,
                    pv_power_w=p.pv_power_w * scale,
                )
                for p in result.forecast_points
            ),
            current_power_w=result.current_power_w * scale,
            total_energy_kwh=result.total_energy_kwh * scale,
        )
    if key != _fingerprint(config, peak):
        raise ValueError("Model changed while calculating")
    validate_curve(result)
    return key, result


def cache_store(hass, entry):
    return Store(
        hass, 1, f"{c.DOMAIN}.{entry.entry_id}.curve", private=True, atomic_writes=True
    )


def problem(reason):
    return HomeAssistantError(translation_domain=c.DOMAIN, translation_key=reason)


_SOURCE_ERRORS = (OSError, ValueError, TypeError, LookupError, ArithmeticError)


def _models(sources):
    keys = {}
    for key, (config, peak) in sources.items():
        try:
            keys[key] = _fingerprint(config, peak)
        except _SOURCE_ERRORS:
            keys[key] = None
    return keys


def _calculate_site(sources, now):
    """Run off-loop, reuse identical weather requests within this batch only."""
    weather_cache = {} if len(sources) > 1 else None
    results = {}
    for key, (config, peak) in sources.items():
        try:
            results[key] = _calculate(config, peak, now, weather_cache)
        except _SOURCE_ERRORS as exc:
            # Never include paths or coordinates from an exception in a log.
            _LOGGER.debug("PV array failed (%s)", type(exc).__name__)
            results[key] = None
    return results


class PvForecastCoordinator(DataUpdateCoordinator[PvForecastResult]):
    """Weather refreshes share one task. Local ticks can never reset fetch errors."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        super().__init__(hass, _LOGGER, name=c.DOMAIN, config_entry=entry)
        self.entry = entry
        self.cfg = settings(entry)
        self.arrays = site_arrays(entry, self.cfg)
        self.learning = Learning(
            hass, entry, self.arrays, self.cfg, registry=er.async_get(hass)
        )
        self.production = self.learning.production
        self.histories = self.learning.histories
        self.trace = Trace(hass, entry, self.production, self.learning.meter_ids)
        self.sources = {
            key: (a.config, a.peak)
            for key, a in self.arrays.items()
            if key not in self.learning.plants
        }
        self._learning_lock = asyncio.Lock()
        self.config = self.arrays["primary"].config
        self.site = (
            self.arrays["primary"]
            if len(self.arrays) == 1
            else Projection("total", entry.title, self.config)
        )
        self.zone = UTC
        self.store = cache_store(hass, entry)
        self._request: asyncio.Task | None = None
        self._stopping = False
        self._retry_after = None
        self.last_attempt = None

    @property
    def status(self):
        return self.site.status

    @property
    def view(self):
        return self.site.view

    @property
    def expires_at(self):
        return self.site.expires_at

    @property
    def series(self):
        return self.site.series

    async def _source_keys(self):
        keys = await self.hass.async_add_executor_job(_models, self.sources)
        keys.update({k: self.learning.keys[k] for k in self.learning.plants})
        return keys

    async def _check_models(self):
        keys = await self._source_keys()
        for key, source in self.arrays.items():
            source.model_error = not keys[key] or source.fingerprint != keys[key]

    def _project(self, now, *, rebuild=False):
        """Keep valid individual arrays visible if one prevents a site forecast."""
        for source in self.arrays.values():
            source.project(now, self.zone)
        if len(self.arrays) > 1:
            sources = self.arrays.values()
            self.site.failed = any(a.failed for a in sources)
            self.site.cached = any(a.cached for a in sources)
            self.site.model_error = any(a.model_error for a in sources)
            if rebuild:
                aggregate = None
                if all(a.view for a in sources):
                    try:
                        aggregate = combine([a.data for a in sources])
                    except ValueError:
                        _LOGGER.warning("PV arrays have no valid common coverage")
                self.site.set_curve(aggregate)
            self.site.project(now, self.zone)
            if not all(a.view for a in sources):
                self.site.view = None
                self.site.expires_at = None
            elif self.site.view:
                # The newest calculation must never extend an older cache's life.
                self.site.expires_at = min(a.expires_at for a in sources)
        self.data = self.site.data

    async def async_prepare(self):
        self.zone = await dt_util.async_get_time_zone(self.config.timezone) or UTC
        await self.learning.async_load(self.zone)
        await self.trace.async_load(dt_util.utcnow())
        keys = await self._source_keys()
        try:
            payload = await self.store.async_load() or {}
        except (OSError, ValueError, HomeAssistantError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        # 0.3.0 stored just one curve. Never interpret it as a new site total.
        saved = payload.get("arrays", {"primary": payload})
        if not isinstance(saved, dict):
            saved = {}
        now = dt_util.utcnow()
        upgraded = False
        for key, source in self.arrays.items():
            source.fingerprint = keys[key]
            if not keys[key]:
                source.model_error = True
                continue
            try:
                raw = saved.get(key)
                curve = decode(raw, keys[key])
                if (
                    curve is None
                    and key in self.learning.plants
                    and (legacy := self.learning.legacy_curves.get(key))
                ):
                    curve = decode(raw, legacy)
                    if curve is not None:
                        upgraded = True
                if curve:
                    if curve.generated_at > now:
                        raise ValueError("Future cache")
                    source.set_curve(curve)
                    if key in self.learning.plants:
                        self.learning.restore(key, curve, raw.get("learning"))
                    source.cached = True
                    source.failed = raw.get("failed", False)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                _LOGGER.warning("Ignoring invalid PV array cache")
        if upgraded:
            await self._save()
        self.last_update_success = not any(a.failed for a in self.arrays.values())
        self._project(now, rebuild=True)
        if self.view and self.last_update_success:
            # Only original issued curves survive a restart, never live corrections.
            self.learning.record_site([a.data for a in self.arrays.values()])
            await self.learning.async_save()

    def async_start(self):
        self.entry.async_on_unload(
            async_track_utc_time_change(self.hass, self._tick, second=0)
        )
        self.entry.async_on_unload(async_at_started(self.hass, self._started))

    async def _started(self, hass):
        await self._tick(dt_util.utcnow(), initial=True)

    async def _tick(self, now, initial=False):
        if self._stopping or self.hass.is_stopping or not self.hass.is_running:
            return
        if not self._request or self._request.done():
            await self._check_models()
        self._project(now)
        self.async_update_listeners()
        if self._stopping or self._request and not self._request.done():
            return
        hours = self.cfg[c.CONF_REFRESH]
        due = (
            not self.view
            or self.site.model_error
            or not self.last_update_success
            or (hours and now >= self.data.generated_at + timedelta(hours=hours))
        )
        if (
            due
            and (hours or initial and not self.view)
            and (not self._retry_after or now >= self._retry_after)
        ):
            await self.async_request_refresh()
        elif (
            self.learning.keys
            and (initial or now.minute % 15 == 0)
            and not self._learning_lock.locked()
        ):
            async with self._learning_lock:
                await self.learning.async_prepare_day(now, forecast=False)
                if await self.learning.async_nowcast(self.arrays, now):
                    self._project(now, rebuild=True)
                self.async_update_listeners()
        if not self._stopping and not self._learning_lock.locked():
            await self.trace.async_capture(self.arrays, now)

    async def async_request_refresh(self):
        if self._stopping:
            raise problem("not_loaded")
        if not self._request or self._request.done():
            self._request = self.entry.async_create_background_task(
                self.hass, self._refresh(), "pv_forecast_planner.refresh"
            )
        await asyncio.shield(self._request)

    async def _refresh(self):
        self.last_attempt = dt_util.utcnow()
        await self.async_refresh()
        if self._stopping:
            return
        if not self.last_update_success:
            self._retry_after = dt_util.utcnow() + timedelta(minutes=15)
            self._project(dt_util.utcnow())
            self.async_update_listeners()

    async def _save(self):
        curves = {
            key: encode(
                self.learning.raw.get(key, source.data),
                source.fingerprint,
                failed=source.failed,
            )
            for key, source in self.arrays.items()
            if source.data and source.fingerprint
        }
        for key in curves.keys() & self.learning.plants.keys():
            curves[key]["learning"] = self.learning.metadata(key)
        try:
            await self.store.async_save({"arrays": curves})
        except (OSError, HomeAssistantError):
            _LOGGER.warning("Failed to persist PV curves")

    async def _async_update_data(self):
        async with self._learning_lock:
            return await self._update_curves()

    async def _update_curves(self):
        await self.learning.async_prepare_day(dt_util.utcnow(), forecast=True)
        issued = dt_util.utcnow()
        results = await self.hass.async_add_executor_job(
            _calculate_site, self.sources, issued
        )
        results.update(await self.learning.async_forecasts(issued))
        now = dt_util.utcnow()
        for key, result in results.items():
            source = self.arrays[key]
            if result and window(
                result[1], now, self.zone, source.config.forecast_days
            ):
                source.fingerprint, curve = result
                source.set_curve(curve)
                source.failed = source.model_error = source.cached = False
                self.learning.record(key, curve)
            else:
                source.failed = True
        if all(not a.failed for a in self.arrays.values()):
            self.learning.record_site([a.data for a in self.arrays.values()])
        await self.learning.async_nowcast(self.arrays, now)
        self._project(now, rebuild=True)
        await self.trace.async_capture(self.arrays, now, refresh=True)
        await self._save()
        await self.learning.async_save()
        if not self.view or self.site.failed:
            raise UpdateFailed("PV forecast failed for one or more arrays")
        self._retry_after = None
        return self.site.data

    async def async_shutdown(self):
        self._stopping = True
        if self._request and not self._request.done():
            self._request.cancel()
            await asyncio.gather(self._request, return_exceptions=True)
        await super().async_shutdown()


type PvEntry = ConfigEntry[PvForecastCoordinator]
