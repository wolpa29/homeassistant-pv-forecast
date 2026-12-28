"""Coordinate weather requests and local time projections."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_utc_time_change
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import const as c
from .pv.forecast import (
    PvForecastConfig,
    PvForecastResult,
    create_pv_forecast,
    get_model,
)
from .pv.model import model_fingerprint
from .settings import digest, forecast_config, settings
from .timeline import MAX_AGE, Window, decode, encode, validate_curve, window

_LOGGER = logging.getLogger(__name__)


def _fingerprint(config: PvForecastConfig, peak: float) -> str:
    return digest([2, asdict(config), peak, model_fingerprint(config.model_dir)])


def _calculate(config: PvForecastConfig, peak: float, now: datetime):
    """Blocking I/O and numeric work stay entirely outside HA's event loop."""
    key = _fingerprint(config, peak)
    result = create_pv_forecast(config, now=now)
    if peak > 0:
        model_peak = get_model(str(config.model_dir)).observed_peak_w
        scale = peak / model_peak
        result = replace(
            result,
            forecast_points=tuple(
                replace(
                    p,
                    pv_power_w=p.pv_power_w * scale,
                    safe_pv_power_w=p.safe_pv_power_w * scale,
                )
                for p in result.forecast_points
            ),
            current_power_w=result.current_power_w * scale,
            safe_current_power_w=result.safe_current_power_w * scale,
            total_energy_kwh=result.total_energy_kwh * scale,
            safe_total_energy_kwh=result.safe_total_energy_kwh * scale,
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


class PvForecastCoordinator(DataUpdateCoordinator[PvForecastResult]):
    """Weather refreshes share one task. Local ticks can never reset fetch errors."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        super().__init__(hass, _LOGGER, name=c.DOMAIN, config_entry=entry)
        self.entry = entry
        self.cfg = settings(entry)
        self.config = forecast_config(self.cfg)
        self.peak = (
            float(self.cfg[c.CONF_PEAK])
            if self.cfg[c.CONF_MODEL_DIR] == c.SAMPLE_MODEL
            else 0
        )
        self.zone = UTC
        self.store = cache_store(hass, entry)
        self.view: Window | None = None
        self._request: asyncio.Task | None = None
        self._fingerprint = None
        self._stopping = False
        self._running_from_cache = False
        self._retry_after = None
        self.last_attempt = None
        self.model_error = False
        self.series = ([], [])

    @property
    def status(self):
        if not self.view:
            if not self.last_update_success or self.model_error:
                return "error"
            return "expired" if self.data else "missing"
        if self.model_error or self._running_from_cache or not self.last_update_success:
            return "cached"
        return "partial" if self.view.partial else "fresh"

    @property
    def expires_at(self):
        return (
            min(self.view.end, self.data.generated_at + MAX_AGE) if self.view else None
        )

    async def _check_model(self):
        """Detect a replaced model even between weather requests."""
        try:
            key = await self.hass.async_add_executor_job(
                _fingerprint, self.config, self.peak
            )
            self.model_error = self._fingerprint != key
        except (OSError, ValueError):
            self.model_error = True

    def _project(self, now):
        self.view = window(self.data, now, self.zone, self.config.forecast_days)

    def _new_series(self, curve):
        self.series = tuple(
            [
                [p.timestamp.isoformat(), round(getattr(p, key), 1)]
                for p in curve.forecast_points
            ]
            for key in ("pv_power_w", "safe_pv_power_w")
        )

    async def async_prepare(self):
        self.zone = await dt_util.async_get_time_zone(self.config.timezone)
        if self.zone is None:
            self.zone = UTC
            self.model_error = True
        try:
            self._fingerprint = await self.hass.async_add_executor_job(
                _fingerprint, self.config, self.peak
            )
        except (OSError, ValueError):
            self.model_error = True
            return
        try:
            payload = await self.store.async_load()
            if curve := decode(payload, self._fingerprint):
                now = dt_util.utcnow()
                if curve.generated_at > now + timedelta(minutes=1):
                    raise ValueError("Future cache")
                self._new_series(curve)
                self.data = curve
                self._project(now)
                self._running_from_cache = True
                self.last_update_success = not payload.get("failed", False)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError,
            HomeAssistantError,
        ):
            _LOGGER.warning("Ignoring invalid PV cache, a new forecast is required")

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
        if self.data and (not self._request or self._request.done()):
            await self._check_model()
        self._project(now)
        self.async_update_listeners()
        if self._stopping or self._request and not self._request.done():
            return
        hours = self.cfg[c.CONF_REFRESH]
        due = (
            not self.view
            or self.model_error
            or not self.last_update_success
            or (hours and now >= self.data.generated_at + timedelta(hours=hours))
        )
        if (
            due
            and (hours or initial and not self.view)
            and (not self._retry_after or now >= self._retry_after)
        ):
            await self.async_request_refresh()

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
            if self.data:
                await self._save(self.data, failed=True)
            self._project(dt_util.utcnow())
            self.async_update_listeners()

    async def _save(self, result, *, failed=False):
        try:
            await self.store.async_save(
                encode(result, self._fingerprint, failed=failed)
            )
        except (OSError, HomeAssistantError):
            _LOGGER.warning("Failed to persist PV curve")

    async def _async_update_data(self):
        try:
            key, result = await self.hass.async_add_executor_job(
                _calculate, self.config, self.peak, dt_util.utcnow()
            )
            view = window(
                result, dt_util.utcnow(), self.zone, self.config.forecast_days
            )
            if not view:
                raise ValueError("No current data")
        except (OSError, ValueError, TypeError, LookupError, ArithmeticError) as exc:
            self.model_error = isinstance(exc, (FileNotFoundError, PermissionError))
            raise UpdateFailed(f"PV forecast failed ({type(exc).__name__})") from None
        self._fingerprint = key
        await self._save(result)
        self.view = view
        self._new_series(result)
        self._retry_after = None
        self.model_error = False
        self._running_from_cache = False
        return result

    async def async_shutdown(self):
        self._stopping = True
        if self._request and not self._request.done():
            self._request.cancel()
            await asyncio.gather(self._request, return_exceptions=True)
        await super().async_shutdown()


type PvEntry = ConfigEntry[PvForecastCoordinator]
