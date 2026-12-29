"""Half-open UTC intervals. Only local calendar boundaries use the site zone."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from .pv.forecast import PvForecastPoint, PvForecastResult
from .pv.weather import INTERVAL as STEP

MAX_AGE = timedelta(hours=26)
MAX_POINTS = 7 * 96 + 8  # Extra intervals for clocks going back.


@dataclass(frozen=True, slots=True)
class Window:
    power: float
    safe_power: float
    remaining: float
    safe_remaining: float
    today: float | None
    tomorrow: float | None
    next_24h: float | None
    peak: float | None
    peak_time: datetime | None
    current_slot: datetime
    end: datetime
    partial: bool


def utc_time(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Naive time in forecast")
    return value.astimezone(UTC)


def _valid_power(value: object) -> bool:
    # JSON booleans must not count as a measurement of 1 or 0 W.
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def validate_curve(curve: PvForecastResult) -> None:
    """Check all intervals once at the boundary, before caching or publishing."""
    points = curve.forecast_points
    if not 1 <= len(points) <= MAX_POINTS:
        raise ValueError("Invalid forecast length")
    expected = utc_time(points[0].timestamp)
    if expected.minute % 15 or expected.second or expected.microsecond:
        raise ValueError("Off-grid timestamp")
    generated = utc_time(curve.generated_at)
    if (
        not expected <= generated < expected + STEP
        or utc_time(curve.current_slot) != expected
    ):
        raise ValueError("Invalid start time")
    for point in points:
        if (
            utc_time(point.timestamp) != expected
            or not _valid_power(point.pv_power_w)
            or not _valid_power(point.safe_pv_power_w)
            or point.safe_pv_power_w > point.pv_power_w
        ):
            raise ValueError("Invalid or incomplete time series")
        expected += STEP
    if not _valid_power(curve.total_energy_kwh) or not _valid_power(
        curve.safe_total_energy_kwh
    ):
        raise ValueError("Invalid forecast energy")


def _from_points(
    generated: datetime, points: tuple[PvForecastPoint, ...]
) -> PvForecastResult:
    """Rebuild the summary using only the unused part of the first interval."""
    first = points[0]
    fraction = (first.timestamp + STEP - generated) / STEP
    result = PvForecastResult(
        generated,
        first.timestamp,
        first.pv_power_w,
        first.safe_pv_power_w,
        first.pv_energy_kwh * fraction + sum(p.pv_energy_kwh for p in points[1:]),
        first.safe_pv_energy_kwh * fraction
        + sum(p.safe_pv_energy_kwh for p in points[1:]),
        points,
    )
    validate_curve(result)
    return result


def combine(curves: Sequence[PvForecastResult]) -> PvForecastResult:
    """Sum only the UTC intervals covered by every array at this site.

    The newest generation defines the common start. The caller must enforce
    the expiry of each individual source, including older cached forecasts.
    """
    if not curves:
        raise ValueError("No PV forecasts to combine")
    for curve in curves:
        validate_curve(curve)
    generated = max(utc_time(c.generated_at) for c in curves)
    start = max(utc_time(c.current_slot) for c in curves)
    # Each validated series has consecutive quarter hours. Align the starts,
    # then stop exactly when the shortest remaining series ends.
    aligned = [
        c.forecast_points[(start - utc_time(c.current_slot)) // STEP :] for c in curves
    ]
    points = tuple(
        PvForecastPoint(
            start + index * STEP,
            sum(p.pv_power_w for p in slot),
            sum(p.safe_pv_power_w for p in slot),
        )
        for index, slot in enumerate(zip(*aligned, strict=False))
    )
    if not points:
        raise ValueError("No common PV intervals")
    return _from_points(generated, points)


def window(
    curve: PvForecastResult | None, now: datetime, zone: tzinfo, days: int
) -> Window | None:
    """Project a validated forecast. A missing time range has no energy estimate."""
    if not curve or not curve.forecast_points:
        return None
    now = utc_time(now)
    points = curve.forecast_points
    generated = utc_time(curve.generated_at)
    first = utc_time(points[0].timestamp)
    end = first + len(points) * STEP
    if now < generated or now >= min(end, generated + MAX_AGE):
        return None
    index = (now - first) // STEP
    point = points[index]
    day = now.astimezone(zone).date()

    def midnight(local_day: date) -> datetime:
        return datetime.combine(local_day, time.min, zone).astimezone(UTC)

    tomorrow = midnight(day + timedelta(days=1))
    after = midnight(day + timedelta(days=2))
    requested = midnight(generated.astimezone(zone).date() + timedelta(days=days))

    def energy(start: datetime, stop: datetime, *, safe: bool = False) -> float:
        """Integrate only the covered seconds of the first and last interval."""
        slot = (start - first) // STEP
        timestamp = first + slot * STEP
        total = 0.0
        while timestamp < stop:
            p = points[slot]
            following = timestamp + STEP
            overlap = min(stop, following) - max(start, timestamp)
            watts = p.safe_pv_power_w if safe else p.pv_power_w
            total += watts * (overlap.total_seconds() / 3600000)
            timestamp = following
            slot += 1
        return round(total, 4)

    rolling_end = now + timedelta(hours=24)
    peak = None
    if tomorrow <= end:
        peak = max(
            (p for p in points[index:] if p.timestamp < tomorrow),
            key=lambda p: p.pv_power_w,
            default=None,
        )
    return Window(
        power=point.pv_power_w,
        safe_power=point.safe_pv_power_w,
        remaining=energy(now, end),
        safe_remaining=energy(now, end, safe=True),
        today=energy(now, tomorrow) if tomorrow <= end else None,
        tomorrow=energy(tomorrow, after) if after <= end else None,
        next_24h=energy(now, rolling_end) if rolling_end <= end else None,
        peak=peak.pv_power_w if peak else None,
        peak_time=utc_time(peak.timestamp) if peak and peak.pv_power_w > 0 else None,
        current_slot=utc_time(point.timestamp),
        end=end,
        partial=end < requested,
    )


def encode(curve: PvForecastResult, key: str, *, failed: bool = False) -> dict:
    return {
        "fingerprint": key,
        "failed": failed,
        "generated": curve.generated_at.isoformat(),
        "points": [
            [p.timestamp.isoformat(), p.pv_power_w, p.safe_pv_power_w]
            for p in curve.forecast_points
        ],
    }


def decode(payload: dict | None, key: str) -> PvForecastResult | None:
    """Discard foreign caches. Never repair missing intervals with invented zeros."""
    if not isinstance(payload, dict) or payload.get("fingerprint") != key:
        return None
    raw = payload.get("points")
    if (
        not isinstance(raw, list)
        or not 1 <= len(raw) <= MAX_POINTS
        or not isinstance(payload.get("failed", False), bool)
    ):
        raise ValueError("Invalid forecast cache")
    try:
        generated = utc_time(datetime.fromisoformat(payload["generated"]))
        points = tuple(
            PvForecastPoint(utc_time(datetime.fromisoformat(t)), w, s)
            for t, w, s in raw
        )
        if any(
            not _valid_power(p.pv_power_w) or not _valid_power(p.safe_pv_power_w)
            for p in points
        ):
            raise ValueError("Invalid cached power")
        return _from_points(generated, points)
    except (TypeError, KeyError, OverflowError) as err:
        raise ValueError("Invalid forecast cache") from err
