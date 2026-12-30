# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Fetch two independent weather products without transmitting production data."""

from __future__ import annotations

import logging
import math
import time
from datetime import UTC, datetime, timedelta

from .adaptive import HOUR, Series
from .weather import OPEN_METEO_FORECAST_ENDPOINT, fetch_json, utc_request_dates

_LOGGER = logging.getLogger(__name__)
ARCHIVE = "https://previous-runs-api.open-meteo.com/v1/forecast"
FIELDS = (
    "shortwave_radiation",
    "direct_normal_irradiance",
    "diffuse_radiation",
    "temperature_2m",
    "cloud_cover",
    "wind_speed_10m",
    "snowfall",
)
DEFAULTS = (None, None, None, 15.0, 50.0, 8.0, 0.0)
BOUNDS = ((0, 1800), (0, 1800), (0, 1800), (-90, 75), (0, 100), (0, 500), (0, 200))


def providers(secondary):
    return [secondary, "gfs_global" if secondary != "gfs_global" else "ecmwf_ifs025"]


def parse(block, suffix="", step=HOUR) -> Series:
    """Solar fields average the preceding interval. Use forecast end values for air and wind."""
    rows = {}
    times = block.get("time")
    if not isinstance(times, list):
        raise TypeError("Missing time series")
    columns = [block.get(k + suffix) or [] for k in FIELDS]
    for i, stamp in enumerate(times):
        if not isinstance(stamp, (int, float)) or stamp % step.total_seconds():
            raise ValueError("Invalid archive timestamp")
        start = datetime.fromtimestamp(stamp, UTC) - step
        if start in rows:
            raise ValueError("Duplicate weather hour")
        values = []
        for column, default, (lo, hi) in zip(columns, DEFAULTS, BOUNDS, strict=True):
            raw = column[i] if i < len(column) else None
            if (
                type(raw) not in (int, float)
                or not math.isfinite(raw)
                or not lo <= raw <= hi
            ):
                raw = default
            if raw is None:
                break
            values.append(raw)
        else:
            rows[start] = tuple(values)
    return rows


def fetch_sources(config, start, stop, *, archive=False, previous=None):
    """Keep good data from either provider. Fill archive incrementally, re-check lagging runs."""
    sources = {}
    suffix = "_previous_day1" if archive else ""
    endpoint = ARCHIVE if archive else OPEN_METEO_FORECAST_ENDPOINT
    for model in providers(config.secondary_forecast_model):
        past = (previous or {}).get(model, {})
        rows = {t: v for t, v in past.items() if start <= t < stop}
        first = start if not rows else max(start, max(rows) - timedelta(days=2))
        if first >= stop:
            continue
        params = {
            "latitude": config.latitude,
            "longitude": config.longitude,
            **utc_request_dates(first, stop, include_stop=True),
            "models": model,
            # Keep the older seven-column cache readable without requesting
            # an unused snowfall series from either provider.
            "hourly": ",".join(k + suffix for k in FIELDS if k != "snowfall"),
        }
        try:
            block = fetch_json(endpoint, params, deadline=time.monotonic() + 15)[
                "hourly"
            ]
            rows.update(
                {t: v for t, v in parse(block, suffix).items() if first <= t < stop}
            )
        except (
            ValueError,
            TypeError,
            AttributeError,
            ArithmeticError,
            LookupError,
            OSError,
        ) as exc:
            _LOGGER.debug("Weather product unavailable (%s)", type(exc).__name__)
        if rows:
            sources[model] = rows
    return sources
