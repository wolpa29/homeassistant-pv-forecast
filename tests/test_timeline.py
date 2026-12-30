# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Fixed UTC and local calendar cases for the HA projection and forecast cache."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.pv_forecast_planner.pv.forecast import (
    PvForecastPoint,
    PvForecastResult,
)
from custom_components.pv_forecast_planner.timeline import (
    MAX_AGE,
    STEP,
    decode,
    encode,
    validate_curve,
    window,
)

VIENNA = ZoneInfo("Europe/Vienna")
START = datetime(2026, 6, 1, 10, tzinfo=UTC)


def fixed(powers, start=START, elapsed=timedelta()):
    points = tuple(
        PvForecastPoint(start + i * STEP, float(power))
        for i, power in enumerate(powers)
    )
    first = points[0]
    energy = sum(powers) / 4000 - first.pv_power_w * elapsed.total_seconds() / 3600000
    curve = PvForecastResult(
        start + elapsed,
        start,
        first.pv_power_w,
        energy,
        points,
    )
    validate_curve(curve)
    return curve


def test_running_quarter_does_not_inflate_energy():
    curve = fixed([0, 4000])
    views = [window(curve, START + timedelta(minutes=i), VIENNA, 2) for i in range(30)]
    assert [views[i].remaining for i in [0, 7, 15, 21, 29]] == [1, 1, 1, 0.6, 0.0667]
    assert [v.remaining for v in views] == sorted(
        [v.remaining for v in views], reverse=True
    )
    assert views[7].power == 0
    assert views[15].power == 4000
    assert views[-1].end == START + 2 * STEP
    assert window(curve, START + 2 * STEP, VIENNA, 2) is None


def test_half_open_window_and_cache_expiry():
    curve = fixed([1000] * 192, elapsed=timedelta(minutes=6))
    assert window(None, START, VIENNA, 2) is None
    assert window(curve, START, VIENNA, 2) is None
    assert window(curve, curve.generated_at + MAX_AGE, VIENNA, 2) is None
    assert window(curve, curve.generated_at + MAX_AGE - timedelta(seconds=1), VIENNA, 2)
    raw = encode(curve, "model", failed=True)
    assert raw["failed"]
    assert decode(raw, "other") is None
    assert decode({}, "model") is None
    copy = decode(raw, "model")
    assert copy.forecast_points == curve.forecast_points
    assert copy.total_energy_kwh == pytest.approx(47.9)
    assert all(len(row) == 2 for row in raw["points"])


def test_legacy_cache_retains_only_the_original_power():
    curve = fixed([1200, 800])
    raw = encode(curve, "model")
    legacy = raw | {"points": [[stamp, w, w * 0.75] for stamp, w in raw["points"]]}
    restored = decode(legacy, "model")
    assert restored == curve
    assert encode(restored, "model") == raw


def test_partial_day_is_unknown_instead_of_zero():
    curve = fixed([1000] * 47)
    view = window(curve, START, VIENNA, 2)
    assert view.remaining == 11.75
    assert view.partial
    assert view.today is view.tomorrow is view.next_24h is None
    assert view.peak is view.peak_time is None
    view = window(fixed([0] * 48), START, VIENNA, 2)
    assert view.today == view.peak == 0
    assert view.peak_time is None
    assert view.tomorrow is None


def test_local_days_and_rolling_24h_use_different_bounds():
    # Site noon at 10:00 UTC. Tomorrow's higher power must not set today's peak.
    curve = fixed([1000] * 47 + [2000] + [4000] * 96)
    now = START + timedelta(minutes=9)
    view = window(curve, now, VIENNA, 2)
    assert not view.partial
    assert view.today == 12.1
    assert view.tomorrow == 96
    assert view.next_24h == 60.7
    assert view.remaining == 108.1
    assert view.peak == 2000
    assert view.peak_time == START + 47 * STEP
    assert window(fixed([1000] * 96), START, VIENNA, 2).next_24h == 24
    assert window(fixed([1000] * 96), now, VIENNA, 2).next_24h is None


@pytest.mark.parametrize(("day", "hours"), [("2026-03-29", 23), ("2026-10-25", 25)])
def test_dst_calendar_day_and_second_autumn_hour(day, hours):
    local = datetime.fromisoformat(day).replace(tzinfo=VIENNA)
    start = local.astimezone(UTC)
    curve = fixed([1000] * ((hours + 24) * 4), start)
    view = window(curve, local, VIENNA, 2)
    assert view.today == hours
    assert view.next_24h == view.tomorrow == 24
    assert view.end == (local + timedelta(days=2)).astimezone(UTC)
    assert not view.partial
    yesterday = start - timedelta(hours=24)
    assert (
        window(
            fixed([1000] * ((hours + 24) * 4), yesterday), yesterday, VIENNA, 2
        ).tomorrow
        == hours
    )
    if hours == 25:
        repeated = local.replace(hour=2)
        first = window(curve, repeated, VIENNA, 2)
        second = window(curve, repeated.replace(fold=1), VIENNA, 2)
        assert second.current_slot - first.current_slot == timedelta(hours=1)
        assert first.remaining - second.remaining == 1


@pytest.mark.parametrize(
    "damage",
    [
        {"generated": "2026-06-01T10:00:00"},
        {"generated": "2026-06-01T10:15:00Z"},
        {"failed": "false"},
        {"points": []},
        {"points": [["2026-06-01T10:00:00Z"]]},
        {"points": [["2026-06-01T10:00:00Z", 1000, 1001, 1002]]},
        {"points": [["2026-06-01T10:00:00Z", -1]]},
        {"points": [["2026-06-01T10:00:00Z", float("inf")]]},
        {"points": [["2026-06-01T10:00:00Z", float("nan")]]},
        {"points": [["2026-06-01T10:00:00Z", True]]},
        {"points": [["2026-06-01T09:59:00Z", 1000]]},
    ],
)
def test_bad_cache_is_rejected(damage):
    payload = encode(fixed([1000]), "a")
    with pytest.raises(ValueError):
        decode(payload | damage, "a")


def test_curve_gap_and_duplicate_rejected():
    curve = fixed([1000] * 4)
    for indices in [(0, 2, 3), (0, 1, 1)]:
        points = tuple(curve.forecast_points[i] for i in indices)
        broken = replace(curve, forecast_points=points)
        with pytest.raises(ValueError):
            validate_curve(broken)
        with pytest.raises(ValueError):
            decode(encode(broken, "a"), "a")
