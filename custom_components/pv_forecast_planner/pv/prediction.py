# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Generate site-local forecasts, keeping yesterday's snapshots immutable."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from statistics import fmean
from zoneinfo import ZoneInfo

from .adaptive import HOUR, daylight_hour
from .forecast import PvForecastPoint, floor_to_interval
from .skill_weights import blend_weights, projected_power
from .weather import INTERVAL


def hour_predictions(site, learner, weather, ledger, actual, cutoff, now, end, factor):
    """Emit complete hourly intervals only. Each lead has its own forecast-error history."""
    zone = ZoneInfo(site.timezone)
    weights = {}
    frames = {}
    power = {}
    # Include the previous hour for recent-reading comparisons and interpolation.
    start = now.replace(minute=0, second=0, microsecond=0)
    stamp = start - HOUR
    while stamp < end:
        day = stamp.astimezone(zone).date()
        horizon = (day - now.astimezone(zone).date()).days
        lead = max(0, min(horizon, 1))
        if lead not in weights:
            weights[lead] = blend_weights(
                learner.weights, ledger, actual, cutoff, lead, site.peak, site=site
            )
        inputs = {s: w[stamp] for s, w in weather.items() if stamp in w}
        if not inputs:
            if stamp >= start:
                break
        else:
            _, values = learner.forecast(site, stamp, inputs)
            power[stamp] = projected_power(
                values,
                weights[lead],
                factor,
                fmean(w[3] for w in inputs.values()),
                max(0, horizon),
            )
            if stamp >= start and 0 <= horizon <= 1:
                frames.setdefault((day, lead), []).append((stamp, values))
        stamp += HOUR
    snapshots = {}
    for (day, lead), pairs in frames.items():
        first = pairs[0][0]
        midnight = datetime.combine(day, time.min, zone).astimezone(UTC)
        stop = datetime.combine(day + timedelta(days=1), time.min, zone).astimezone(UTC)
        # No retrospective scores for hours that had already started producing.
        if pairs[-1][0] + HOUR < stop or any(
            daylight_hour(site.sun(midnight + i * HOUR + HOUR / 2)[0])
            for i in range(max(0, int((first - midnight) / HOUR)))
        ):
            continue
        if not lead and site.sun(now)[0] >= 0:
            continue
        snapshots[day.isoformat()] = {
            str(lead): {
                "issued": int(now.timestamp()),
                "start": int(first.timestamp()),
                "values": [
                    {k: round(v, 1) for k, v in row.items()} for _, row in pairs
                ],
            }
        }
    return power, snapshots


def quarter_hours(site, power, shapes=None):
    """Distribute each hourly mean without changing energy or exceeding the AC cap."""
    points = {}
    for t, p in power.items():
        slots = [t + i * INTERVAL for i in range(4)]
        if p <= 0:
            points.update(dict.fromkeys(slots, 0.0))
            continue
        delta = (power.get(t + HOUR, p) - power.get(t - HOUR, p)) / 2
        cap = site.limit or site.peak
        slope = max(-min(p, cap - p), min(min(p, cap - p), delta))
        offsets = [slope * (i - 1.5) / 4 for i in range(4)]
        if shapes and (profile := shapes.get(t.hour)):
            # Use a robust local profile for half the correction. Scale all
            # deviations together to preserve the hourly mean at the AC cap.
            offsets = [(v + p * q) / 2 for v, q in zip(offsets, profile, strict=True)]
            center = fmean(offsets)
            offsets = [v - center for v in offsets]
            bound = min(p, max(0.0, cap - p))
            scale = min(1.0, bound / max(1e-12, max(map(abs, offsets))))
            offsets = [scale * v for v in offsets]
        for stamp, v in zip(slots, offsets, strict=True):
            points[stamp] = min(cap, max(0.0, p + v))
    return points


def as_points(power, now, end):
    start = floor_to_interval(now, 15)
    out = []
    while start < end and start in power:
        out.append(PvForecastPoint(start, power[start]))
        start += INTERVAL
    if not out:
        raise ValueError("Missing adaptive forecast")
    return tuple(out)
