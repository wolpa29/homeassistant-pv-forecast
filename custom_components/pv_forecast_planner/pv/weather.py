# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Bounded Open-Meteo requests and DST-safe normalization of 15-minute data."""

from __future__ import annotations

import json
import logging
import math
import time
from datetime import UTC, datetime, timedelta
from datetime import time as day_time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

_LOGGER = logging.getLogger(__name__)
OPEN_METEO_FORECAST_ENDPOINT = "https://api.open-meteo.com/v1/forecast"
REQUEST_TIMEOUT_SECONDS = 12
REQUEST_RETRY_DELAYS_SECONDS = (1, 3)
REQUEST_BUDGET_SECONDS = 45
RETRY_HTTP_STATUS_CODES = {502, 503, 504}
INTERVAL = timedelta(minutes=15)
# Mean radiation values describe the preceding quarter hour. V2 trains on the
# matching interval start. Legacy models retain their original timestamp mapping.
RADIATION_FIELDS = (
    "shortwave_radiation",
    "direct_radiation",
    "diffuse_radiation",
    "direct_normal_irradiance",
    "global_tilted_irradiance",
    "terrestrial_radiation",
    "sunshine_duration",
)
REQUIRED_FIELDS = ("shortwave_radiation", "global_tilted_irradiance")

WEATHER_15_MIN_VARIABLES = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "apparent_temperature",
    "precipitation",
    "rain",
    "snowfall",
    "snow_depth",
    "weather_code",
    "pressure_msl",
    "surface_pressure",
    "cloud_cover",
    "cloud_cover_low",
    "cloud_cover_mid",
    "cloud_cover_high",
    "vapour_pressure_deficit",
    "et0_fao_evapotranspiration",
    "wind_speed_10m",
    "wind_speed_80m",
    "wind_speed_120m",
    "wind_speed_180m",
    "wind_direction_10m",
    "wind_direction_80m",
    "wind_direction_120m",
    "wind_direction_180m",
    "wind_gusts_10m",
    "visibility",
    "shortwave_radiation",
    "direct_radiation",
    "diffuse_radiation",
    "direct_normal_irradiance",
    "global_tilted_irradiance",
    "terrestrial_radiation",
    "is_day",
    "sunshine_duration",
]


def fetch_json(
    endpoint: str, params: dict[str, object], *, deadline: float | None = None
) -> dict:
    """Fetch a bounded response without logging coordinates or a full URL."""
    url = endpoint + "?" + urlencode(params)
    if deadline is None:
        deadline = time.monotonic() + REQUEST_BUDGET_SECONDS
    for attempt in range(len(REQUEST_RETRY_DELAYS_SECONDS) + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with urlopen(
                url, timeout=min(REQUEST_TIMEOUT_SECONDS, remaining)
            ) as response:
                payload = response.read(2_000_001)
            if len(payload) > 2_000_000:
                raise ValueError("Unexpectedly large Open-Meteo response")
            result = json.loads(payload)
            if not isinstance(result, dict):
                raise ValueError("Expected one Open-Meteo site")  # noqa: TRY004
            return result
        except HTTPError as err:
            if err.code not in RETRY_HTTP_STATUS_CODES:
                raise OSError(f"Open-Meteo returned HTTP {err.code}") from None
        except (URLError, TimeoutError, ConnectionError):
            pass
        if attempt >= len(REQUEST_RETRY_DELAYS_SECONDS):
            break
        delay = REQUEST_RETRY_DELAYS_SECONDS[attempt]
        if time.monotonic() + delay >= deadline:
            break
        _LOGGER.debug("Retrying Open-Meteo in %d s", delay)
        time.sleep(delay)
    raise OSError("Open-Meteo unavailable or request time budget exceeded")


def panel_parameters(azimuth_deg: float, tilt_deg: float) -> dict[str, float]:
    """Convert clockwise compass degrees from north to Open-Meteo's south origin."""
    if not 0 <= azimuth_deg <= 360 or not 0 <= tilt_deg <= 90:
        raise ValueError("Invalid panel geometry")
    return {"azimuth": azimuth_deg - 180.0, "tilt": tilt_deg}


def utc_request_dates(
    start: datetime, stop: datetime, *, include_stop: bool
) -> dict[str, str]:
    """Request complete UTC days. Local date queries may use a fixed offset across DST."""
    last = stop if include_stop else stop - INTERVAL
    return {
        "start_date": start.astimezone(UTC).date().isoformat(),
        "end_date": last.astimezone(UTC).date().isoformat(),
        "timezone": "GMT",
        "timeformat": "unixtime",
    }


def fetch_open_meteo_forecast(
    latitude: float,
    longitude: float,
    timezone: str,
    forecast_days: int,
    model: str | None = None,
    *,
    panel: dict[str, float] | None = None,
    now: datetime | None = None,
    deadline: float | None = None,
) -> dict[datetime, dict[str, float]]:
    """Use epoch seconds to keep both occurrences of a repeated local hour."""
    zone = ZoneInfo(timezone)
    day = (now or datetime.now(UTC)).astimezone(zone).date()
    start = datetime.combine(day, day_time.min, zone)
    stop = datetime.combine(day + timedelta(days=forecast_days), day_time.min, zone)
    params = {
        "latitude": latitude,
        "longitude": longitude,
        **utc_request_dates(start, stop, include_stop=bool(panel)),
        "minutely_15": ",".join(WEATHER_15_MIN_VARIABLES),
    }
    if model is not None:
        params["models"] = model
    if panel:
        params.update(panel)
    data = fetch_json(OPEN_METEO_FORECAST_ENDPOINT, params, deadline=deadline)
    rows = parse_minutely_15_forecast(
        data, timezone=timezone, interval_start=bool(panel)
    )
    return {t: row for t, row in rows.items() if start <= t < stop}


def utc_timestamp(value: float | str, zone: ZoneInfo) -> datetime:
    """Decode epoch seconds or source-local ISO time. Reject ambiguous wall times."""
    if isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(value, UTC)
    else:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=zone)
            if dt.utcoffset() != dt.replace(fold=1).utcoffset():
                raise ValueError("Use UTC offsets at a daylight saving transition")
        dt = dt.astimezone(UTC)
    if dt.minute % 15 or dt.second or dt.microsecond:
        raise ValueError("Timestamp is not on a quarter-hour boundary")
    return dt


def parse_minutely_15_forecast(
    data: dict,
    *,
    timezone: str | None = None,
    interval_start: bool = False,
) -> dict[datetime, dict[str, float]]:
    """Keep unknown values distinct from zero and omit unusable intervals."""
    block = data.get("minutely_15")
    if not isinstance(block, dict) or not isinstance(block.get("time"), list):
        raise ValueError("Open-Meteo response does not contain minutely_15 data")  # noqa: TRY004
    zone = ZoneInfo(timezone or data.get("timezone") or "UTC")
    raw = {}
    for index, value in enumerate(block["time"]):
        timestamp = utc_timestamp(value, zone)
        if timestamp in raw:
            raise ValueError("Duplicate weather timestamp")
        row = {}
        for variable in WEATHER_15_MIN_VARIABLES:
            values = block.get(variable)
            if (
                not isinstance(values, list)
                or index >= len(values)
                or values[index] is None
            ):
                continue
            number = float(values[index])
            if math.isfinite(number):
                row[variable] = number
        raw[timestamp] = row
    if interval_start:
        for timestamp in sorted(raw):
            following = raw.get(timestamp + INTERVAL, {})
            for field in RADIATION_FIELDS:
                if field in following:
                    raw[timestamp][field] = following[field]
                else:
                    raw[timestamp].pop(field, None)
    return {
        t: row for t, row in raw.items() if all(key in row for key in REQUIRED_FIELDS)
    }
