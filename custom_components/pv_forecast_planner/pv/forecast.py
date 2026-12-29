"""PV forecast orchestration."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from .features import build_feature_matrix, build_feature_rows
from .model import PvForecastModel, model_fingerprint
from .physical_model import is_night_interval
from .weather import (
    INTERVAL,
    REQUEST_BUDGET_SECONDS,
    fetch_open_meteo_forecast,
    panel_parameters,
)

INTERVAL_MINUTES = 15
_LOGGER = logging.getLogger(__name__)

# Owned by a single site refresh. A failed request is remembered for that
# refresh only, so extra arrays do not multiply network retries.
WeatherRows = dict[datetime, dict[str, float]]
WeatherCache = dict[tuple, WeatherRows | None]


@dataclass(frozen=True)
class PvForecastPoint:
    """One 15-minute PV forecast point."""

    timestamp: datetime
    pv_power_w: float
    safe_pv_power_w: float

    @property
    def pv_energy_kwh(self) -> float:
        """Return energy for this 15-minute point."""
        return self.pv_power_w * INTERVAL_MINUTES / 60 / 1000

    @property
    def safe_pv_energy_kwh(self) -> float:
        """Return safe energy for this 15-minute point."""
        return self.safe_pv_power_w * INTERVAL_MINUTES / 60 / 1000


@dataclass(frozen=True)
class PvForecastResult:
    """PV forecast result for Home Assistant."""

    generated_at: datetime
    current_slot: datetime
    current_power_w: float
    safe_current_power_w: float
    total_energy_kwh: float
    safe_total_energy_kwh: float
    forecast_points: tuple[PvForecastPoint, ...]


@dataclass(frozen=True)
class PvForecastConfig:
    """Runtime configuration for PV forecasting."""

    model_dir: str | Path
    latitude: float
    longitude: float
    timezone: str
    panel_azimuth_deg: float
    panel_tilt_deg: float
    forecast_days: int
    safe_forecast_factor: float | None
    secondary_forecast_model: str


def create_pv_forecast(
    config: PvForecastConfig,
    *,
    now: datetime,
    weather_cache: WeatherCache | None = None,
) -> PvForecastResult:
    """Create a PV forecast from Open-Meteo data and the configured model."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    if (
        not 1 <= config.forecast_days <= 7
        or not -90 <= config.latitude <= 90
        or not -180 <= config.longitude <= 180
    ):
        raise ValueError("Invalid site coordinates or forecast horizon")
    zone = ZoneInfo(config.timezone)
    now = now.astimezone(UTC)
    current_slot = floor_to_interval(now, INTERVAL_MINUTES)
    day = now.astimezone(zone).date()
    end_date = day + timedelta(days=config.forecast_days)
    end = datetime.combine(end_date, time.min, zone).astimezone(UTC)
    model = get_model(str(config.model_dir))
    factor = (
        model.safe_prediction_factor
        if config.safe_forecast_factor is None
        else config.safe_forecast_factor
    )
    if not 0 <= factor <= 1:
        raise ValueError("Forecast factor must be between 0 and 1")

    schema_v2 = model.feature_schema_version == 2
    panel = panel_parameters(config.panel_azimuth_deg, config.panel_tilt_deg)
    params = {
        "latitude": config.latitude,
        "longitude": config.longitude,
        "timezone": config.timezone,
        "forecast_days": config.forecast_days,
        "now": now,
        "panel": panel if schema_v2 else None,
        "deadline": monotonic() + REQUEST_BUDGET_SECONDS,
    }

    def weather(source: str | None = None) -> WeatherRows:
        # Schema 1 requests site weather and uses the panel angles locally.
        # Schema 2 also asks Open-Meteo for panel-specific irradiance.
        key = (
            config.latitude,
            config.longitude,
            config.timezone,
            day,
            config.forecast_days,
            source,
            (panel["azimuth"], panel["tilt"]) if schema_v2 else None,
        )
        if weather_cache is not None and key in weather_cache:
            cached = weather_cache[key]
            if cached is None:
                raise OSError("Weather request failed earlier in this refresh")
            return cached
        try:
            rows = fetch_open_meteo_forecast(**params, model=source)
        except (OSError, ValueError):
            if weather_cache is not None:
                weather_cache[key] = None
            raise
        if weather_cache is not None:
            weather_cache[key] = rows
        return rows

    primary = weather()
    secondary = weather(config.secondary_forecast_model)
    available = primary.keys() & secondary.keys()
    if current_slot not in available:
        raise ValueError("No complete weather data for the current PV interval")
    # Keep contiguous history for lagged features. Never bridge missing data
    # or publish missing irradiance as a real zero.
    start = current_slot
    while start - INTERVAL in available:
        start -= INTERVAL
    stop = current_slot
    while stop < end and stop in available:
        stop += INTERVAL
    if stop < end:
        _LOGGER.warning("Weather coverage truncated at %s", stop.isoformat())
    rows = build_feature_rows(
        {t: row for t, row in primary.items() if start <= t < stop},
        secondary,
        observed_peak_w=model.observed_peak_w,
        latitude=config.latitude,
        longitude=config.longitude,
        timezone=config.timezone,
        panel_azimuth_deg=config.panel_azimuth_deg,
        panel_tilt_deg=config.panel_tilt_deg,
        missing=float("nan") if schema_v2 else 0.0,
    )
    matrix = build_feature_matrix(rows, model.feature_columns)
    daylight = [
        index
        for index, row in enumerate(rows)
        if row["_timestamp"] >= current_slot
        and not is_night_interval(row["solar_elevation_deg"])
    ]
    outputs = model.predict([matrix[i] for i in daylight]) if daylight else []
    powers = dict(zip(daylight, outputs, strict=True))
    points = tuple(
        PvForecastPoint(
            row["_timestamp"], powers.get(i, 0.0), powers.get(i, 0.0) * factor
        )
        for i, row in enumerate(rows)
        if row["_timestamp"] >= current_slot
    )
    current = points[0]
    elapsed_hours = (now - current_slot).total_seconds() / 3600
    return PvForecastResult(
        generated_at=now,
        current_slot=current.timestamp,
        current_power_w=current.pv_power_w,
        safe_current_power_w=current.safe_pv_power_w,
        total_energy_kwh=sum(p.pv_energy_kwh for p in points)
        - current.pv_power_w * elapsed_hours / 1000,
        safe_total_energy_kwh=sum(p.safe_pv_energy_kwh for p in points)
        - current.safe_pv_power_w * elapsed_hours / 1000,
        forecast_points=points,
    )


def floor_to_interval(value: datetime, interval_minutes: int) -> datetime:
    """Floor a datetime to the previous interval boundary."""
    minute = value.minute - (value.minute % interval_minutes)
    return value.replace(minute=minute, second=0, microsecond=0)


_MODEL_LOCK = Lock()


@lru_cache(maxsize=1)
def _load_model(model_dir: str, backend: str, fingerprint: str) -> PvForecastModel:
    """Load one validated model and invalidate on changes to either file."""
    model = PvForecastModel(model_dir, backend=backend)
    model.load()
    # Synthetic feature row checks every column name, including neighbors, offline.
    instant = datetime(2026, 1, 1, 12, tzinfo=UTC)
    sample = {instant: {}}
    rows = build_feature_rows(
        sample,
        sample,
        observed_peak_w=model.observed_peak_w,
        latitude=0.0,
        longitude=0.0,
        timezone="UTC",
        panel_azimuth_deg=180,
        panel_tilt_deg=45,
    )
    try:
        matrix = build_feature_matrix(rows, model.feature_columns)
    except (KeyError, TypeError) as err:
        raise ValueError(f"Unknown forecast feature: {err}") from err
    model.predict(matrix)
    if model_fingerprint(model_dir) != fingerprint:
        raise ValueError("Model changed during validation")
    return model


def get_model(model_dir: str, backend: str = "python") -> PvForecastModel:
    """Load in a worker thread. A cache miss is serialized across callers."""
    with _MODEL_LOCK:
        return _load_model(model_dir, backend, model_fingerprint(model_dir))


def validate_model(model_dir: str | Path) -> str:
    """Check both artifacts before accepting an entry. Call in an executor."""
    with _MODEL_LOCK:
        fingerprint = model_fingerprint(model_dir)
        _load_model(str(model_dir), "python", fingerprint)
        return fingerprint
