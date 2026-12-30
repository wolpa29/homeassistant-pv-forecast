# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Chronological model scoring using frozen, actually issued predictions."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from itertools import pairwise
from statistics import fmean

from .adaptive import HOUR, Hour, Plant, daylight_hour, direction


def blend_weights(
    prior, ledger, actual, cutoff, lead, peak, *, site: Plant | None = None
):
    """Use only previously completed days for this horizon, regularized toward the validation weights."""
    errors = {key: [] for key in prior}
    for day, record in sorted(ledger.items())[-45:]:
        item = record.get(str(lead))
        if not item:
            continue
        start = datetime.fromtimestamp(item["start"], cutoff.tzinfo)
        if (
            start + len(item["values"]) * HOUR > cutoff
            or start < cutoff - 45 * HOUR * 24
        ):
            continue
        deviations = {k: [] for k in prior}
        for i, row in enumerate(item["values"]):
            if not row or not prior.keys() <= row.keys():
                continue
            t = start + HOUR * i
            observed = actual.get(t)
            low = max(row.values()) <= 0.001 * peak
            # Sleeping inverters often send nothing at night. A zero forecast
            # alone cannot establish darkness during a daytime weather outage.
            if (
                observed is None
                and low
                and (site is None or not daylight_hour(site.sun(t + HOUR / 2)[0]))
            ):
                continue
            if (
                observed is None
                or not math.isfinite(observed)
                or not 0 <= observed <= 1.35 * peak
                or (
                    site is not None
                    and observed > 0.005 * peak
                    and site.sun(t + HOUR / 2)[0] < -6
                )
            ):
                deviations = {}
                break
            if low and observed <= 0.001 * peak:
                continue
            for key in deviations:
                if key in row:
                    deviations[key].append((row[key] - observed) / peak)
        if not deviations or min(map(len, deviations.values())) < 4:
            continue
        for key, diff in deviations.items():
            errors[key].append(fmean(map(abs, diff)) + abs(fmean(diff)))
    n = min(map(len, errors.values()), default=0)
    if n < 5:
        return prior
    # Compare identical days. A very short run must not eclipse the historical fit.
    fraction = min(0.8, n / (n + 12))
    live = {k: (0.025 + fmean(v[-28:])) ** -3 for k, v in errors.items()}
    return {
        k: (1 - fraction) * v / sum(prior.values())
        + fraction * live[k] / sum(live.values())
        for k, v in prior.items()
    }


def duration_factor(site, actual, archive, learner, cutoff):
    """Limit carry-over to persistent near-zero production in freezing weather.

    Never infer snow from a single outage. Skip gaps, warm afternoons and weak
    weather signals. Short-lived changes do not modify the long-term fit.
    """
    normal = direction(site.azimuth, site.tilt)
    if not learner.days or not actual:
        return 1.0
    levels = []
    for offset in (1, 2):
        start = cutoff - timedelta(days=offset)
        observed = expected = 0.0
        air = []
        for i in range(24):
            t = start + i * HOUR
            elevation, bearing = site.sun(t + HOUR / 2)
            if not daylight_hour(elevation):
                continue
            if t not in actual:
                return 1.0
            rows = [v[t] for v in archive.values() if t in v]
            if not rows:
                return 1.0
            observed += actual[t]
            air.append(fmean(row[3] for row in rows))
            expected += fmean(
                site.clip(site.baseline(Hour(t, elevation, bearing, row), normal))
                for row in rows
            )
        if not air or max(air) > 5 or expected < site.peak * 0.40:
            return 1.0
        levels.append(observed / expected)
    if max(levels) > 0.24:
        return 1.0
    return max(0.15, min(1.0, 0.12 + levels[0] * 2.2))


def projected_power(components, weights, factor, temperature, lead):
    """Apply the same conservative recovery rule in replay and live inference."""
    den = sum(weights.get(k, 0.0) for k in components)
    if den <= 0:
        raise ValueError("No matching candidate")
    estimate = sum(w * components.get(k, 0.0) for k, w in weights.items()) / den
    if factor < 1:
        recovery = max(0.0, min(1.0, temperature / 6 + lead * 0.15))
        estimate *= factor + (1 - factor) * recovery
    return estimate


def nowcast_ratio(recent, baseline, now, peak):
    """Require consecutive, completed 5-minute readings and sufficient daylight."""
    if len(recent) < 3:
        return None
    stamps = sorted(recent)[-3:]
    if (
        now - stamps[-1] > timedelta(minutes=15)
        or stamps[-1] + timedelta(minutes=5) > now
        or any(b - a != timedelta(minutes=5) for a, b in pairwise(stamps))
    ):
        return None
    watts = [recent[t] for t in stamps]
    if not all(math.isfinite(x) and 0 <= x <= peak * 1.35 for x in watts):
        return None
    reference = [baseline.get(t.replace(minute=t.minute // 15 * 15), 0) for t in stamps]
    if min(reference) < 0.04 * peak:
        return None
    return max(0.15, min(2.0, sum(watts) / sum(reference)))
