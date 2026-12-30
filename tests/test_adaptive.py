# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Offline checks for local PV training, issued forecasts and their evaluation."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import radians, sin
from statistics import fmean
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.pv_forecast_planner.pv import adaptive_weather as weather
from custom_components.pv_forecast_planner.pv.adaptive import (
    HOUR,
    Hour,
    Plant,
    clean_days,
    direction,
    train,
)
from custom_components.pv_forecast_planner.pv.prediction import (
    as_points,
    hour_predictions,
    quarter_hours,
)
from custom_components.pv_forecast_planner.pv.skill_weights import (
    blend_weights,
    duration_factor,
    nowcast_ratio,
    projected_power,
)

ZONE = ZoneInfo("Europe/Vienna")
SITE = Plant(48.2, 16.37, ZONE.key, 10000, 180, 35, limit=8000)
START = datetime(2026, 1, 1, tzinfo=ZONE).astimezone(UTC)
DAY = HOUR * 24
WX = (800, 700, 100, 15, 20, 7.2, 0)
SOURCE = "gfs_global"


def _sample(days, normal=None, efficiency=1):
    """Clear days with known module direction and predictable, local losses."""
    normal = normal or direction(SITE.azimuth, SITE.tilt)
    hourly, actual = {}, {}
    for i in range(days * 24):
        t = START + i * HOUR
        sun = SITE.sun(t + HOUR / 2)
        row = Hour(t, *sun, WX)
        hourly[t] = WX
        actual[t] = SITE.clip(efficiency * row.physical(normal))
    return hourly, actual


def test_physics_units_and_inverter():
    # Beam at normal incidence plus diffuse radiation, 7.2 km/h = 2 m/s.
    panel = direction(180, 0)
    cell = 15 + 800 / (25 + 6.84 * 2)
    fraction = 0.9 * 0.8 * (1 - 0.004 * (cell - 25))
    noon = Hour(START, 90, 180, WX)
    assert noon.physical(panel) == pytest.approx(fraction)
    assert SITE.clip(noon.physical(panel)) == pytest.approx(fraction * 10000)
    assert SITE.clip(1.2) == 8000
    assert SITE.clip(-0.1) == 0
    assert Hour(START, -2, 180, WX).physical(panel) == 0
    assert Hour(START, 75, 180, (0, *WX[1:])).physical(panel) == 0
    assert noon.physical(direction(180, 90)) < noon.physical(panel)
    with pytest.raises(ValueError):
        Plant(48, 16, ZONE.key, 0, 180, 35)


@pytest.mark.parametrize(
    "planes",
    [
        ((0, 90, 30),),
        ((-1, 90, 30),),
        ((10000, 90, 30),),
        ((5000, 90, 30), (5001, 270, 40)),
        ((1000, 361, 30),),
        ((1000, 90, -1),),
        ((float("nan"), 90, 30),),
    ],
)
def test_invalid_planes_leave_no_ambiguous_peak(planes):
    with pytest.raises(ValueError):
        replace(SITE, additional_planes=planes)


@pytest.mark.parametrize("split", [False, True])
def test_limiting_and_training_share_the_meter_side_baseline(split):
    """Compare every learned candidate to a perfect meter on a DC-heavy array."""
    plant = Plant(
        48.2,
        16.37,
        ZONE.key,
        2000,
        90 if split else 180,
        50 if split else 0,
        limit=800,
        additional_planes=((700, 270, 40),) if split else (),
    )
    start = datetime(2026, 5, 1, tzinfo=ZONE).astimezone(UTC)
    cutoff = start + 35 * DAY
    inputs, actual = {}, {}

    def sample(t, irradiance=None):
        sun = plant.sun(t + HOUR / 2)
        z = max(0, sin(radians(sun[0])))
        scale = irradiance / (1000 * z) if irradiance else 1
        wx = (1000 * z * scale, 850 * scale, 150 * z * scale, 20, 10, 7.2, 0)
        row = Hour(t, *sun, wx)
        if split:
            dc = 1300 * row.physical(direction(90, 50)) + 700 * row.physical(
                direction(270, 40)
            )
        else:
            dc = 2000 * row.physical(direction(180, 0))
        return wx, min(dc, 800)

    for i in range(35 * 24):
        t = start + i * HOUR
        inputs[t], actual[t] = sample(t)
    assert sum(w == plant.limit for w in actual.values()) > 100
    model = train(plant, [SOURCE], {SOURCE: inputs}, actual, cutoff)
    assert model.days == 35 and model.models[SOURCE].beta
    cold = train(plant, [SOURCE], {}, {}, cutoff)
    for hour in (8, 12, 17):
        t = cutoff + hour * HOUR
        wx, expected = sample(t, 450 if hour == 12 else None)
        if hour == 12 and not split:
            assert expected == pytest.approx(788.5, abs=0.1)
        assert cold.forecast(plant, t, {SOURCE: wx})[0] == pytest.approx(expected)
        power, candidates = model.forecast(plant, t, {SOURCE: wx})
        assert len(candidates) == 3
        assert all(w == pytest.approx(expected) for w in candidates.values())
        assert power == pytest.approx(expected)
        result, _ = hour_predictions(
            plant, model, {SOURCE: {t: wx}}, {}, actual, cutoff, t, t + HOUR, 1
        )
        assert result[t] == pytest.approx(expected)


def test_mixed_planes_share_one_inverter_and_one_freezing_check():
    north = replace(SITE, azimuth=0, tilt=90, limit=3000)
    mixed = replace(north, additional_planes=((8000, 180, 60),))
    noon = START + 12 * HOUR
    row = Hour(noon, *mixed.sun(noon + HOUR / 2), WX)
    # The south-facing plane can use the full AC allowance on its own.
    assert 8000 * row.physical(direction(180, 60)) > mixed.limit
    model = train(mixed, [SOURCE], {}, {}, START)
    assert model.forecast(mixed, noon, {SOURCE: WX})[0] == mixed.limit
    cold = {START + i * HOUR: (100, 750, 0, -3, 10, 3, 0) for i in range(48)}
    zero = dict.fromkeys(cold, 0)
    fitted = SimpleNamespace(days=10)
    cutoff = START + 2 * DAY
    assert duration_factor(north, zero, {SOURCE: cold}, fitted, cutoff) == 1
    assert duration_factor(mixed, zero, {SOURCE: cold}, fitted, cutoff) < 1


def test_short_winter_day_needs_no_nighttime_readings():
    plant = Plant(53.5, 10, "Europe/Berlin", 2000, 180, 30, 800)
    start = datetime(2026, 12, 21, tzinfo=ZoneInfo(plant.timezone)).astimezone(UTC)
    weather = {start + i * HOUR: WX for i in range(24)}
    actual = {t: 600 for t in weather if plant.sun(t + HOUR / 2)[0] > 0}
    assert len(actual) == 7
    assert len(clean_days(plant, weather, actual, start + DAY, {})) == 1
    del actual[start + 12 * HOUR]
    assert not clean_days(plant, weather, actual, start + DAY, {})


def test_learning_reduces_held_out_error_and_ignores_future():
    hourly, actual = _sample(35, efficiency=0.65)
    cutoff = START + 31 * DAY + 13 * HOUR
    archive = {SOURCE: hourly}
    truncated = {t: v for t, v in actual.items() if t < START + 31 * DAY}
    fit = train(SITE, [SOURCE], archive, truncated, cutoff)
    # Even the morning of the not-yet-complete day is off limits.
    contaminated = {t: truncated.get(t, v * 0.55) for t, v in actual.items()}
    assert train(SITE, [SOURCE], archive, contaminated, cutoff) == fit
    assert fit.days == 31
    assert set(fit.weights) == {SOURCE + "/" + k for k in ("physics", "ridge", "knn")}
    learned, baseline = [], []
    for t, truth in actual.items():
        if t < cutoff or not truth:
            continue
        watts, candidates = fit.forecast(SITE, t, {SOURCE: hourly[t]})
        assert 0 <= watts <= SITE.limit
        learned.append(abs(watts - truth))
        baseline.append(abs(candidates[SOURCE + "/physics"] - truth))
    assert fmean(learned) < 0.5 * fmean(baseline)


def test_decay_choice_is_per_source_and_separate_from_method_scoring():
    """A temporary 60-day loss disappears before two weeks of tuning."""
    weather, truth = _sample(270)
    cutoff = START + 270 * DAY
    boundary = cutoff - 28 * DAY
    recovery = boundary - 14 * DAY
    actual = {
        t: v * 0.65 if recovery - 60 * DAY <= t < recovery else v
        for t, v in truth.items()
    }
    archive = {
        SOURCE: weather,
        "short": {t: v for t, v in weather.items() if t >= cutoff - 145 * DAY},
    }
    model = train(SITE, list(archive), archive, actual, cutoff)
    assert model.models[SOURCE].half_life_days == 120
    assert model.models["short"].half_life_days == 60

    # Change every target in the final scoring block. This must change the
    # method scores but cannot retroactively tune the time decay.
    other = {t: v * 0.55 if t >= boundary else v for t, v in actual.items()}
    changed = train(SITE, list(archive), archive, other, cutoff)
    assert changed.models[SOURCE].half_life_days == 120
    assert changed.models["short"].half_life_days == 60
    assert changed.weights != model.weights

    # A turnaround lasting only the first week is insufficient.
    for t in actual:
        if boundary - 7 * DAY <= t < boundary:
            actual[t] *= 0.65
    unstable = train(SITE, [SOURCE], archive, actual, cutoff)
    assert unstable.models[SOURCE].half_life_days == 60


def test_long_history_alone_does_not_change_decay():
    weather, actual = _sample(200)
    model = train(SITE, [SOURCE], {SOURCE: weather}, actual, START + 200 * DAY)
    assert model.models[SOURCE].half_life_days == 60


def test_readings_never_change_manually_entered_angles():
    # Even a strong signal for another orientation can only affect the residuals.
    hourly, actual = _sample(45, direction(120, 35))
    for days in (0, 45):
        model = train(SITE, [SOURCE], {SOURCE: hourly}, actual, START + days * DAY)
        assert model.models[SOURCE].normal == direction(SITE.azimuth, SITE.tilt)
        assert bool(model.models[SOURCE].beta) == bool(days)


def test_training_window_skips_older_hours_without_modifying_recorder_input():
    hourly, actual = _sample(368)
    original = actual.copy()
    cutoff = START + 368 * DAY
    valid = clean_days(SITE, hourly, actual, cutoff, {})
    assert len(valid) == 366
    assert min(valid) == (START + 2 * DAY).astimezone(ZONE).date()
    assert actual == original


def test_bad_days_and_cold_start_fall_back_to_physics():
    hourly, actual = _sample(10)
    noon = START + 12 * HOUR
    del actual[noon]
    del hourly[noon + DAY]
    actual[START + 2 * DAY] = 900
    actual[noon + 3 * DAY] = 20000
    actual[noon + 4 * DAY] = float("nan")
    for i in range(24):
        actual[START + 5 * DAY + i * HOUR] = 0
    model = train(SITE, [SOURCE, "other"], {SOURCE: hourly}, actual, START + 10 * DAY)
    assert model.days == 4
    assert model.weights == {SOURCE + "/physics": 1, "other/physics": 1}
    forecast, values = model.forecast(SITE, noon, {SOURCE: WX}, {"other/physics": 1})
    assert values == {SOURCE + "/physics": forecast}
    assert forecast > 0
    assert model.forecast(SITE, START, {"other": WX})[0] == 0
    with pytest.raises(ValueError, match="No matching weather"):
        model.forecast(SITE, noon, {"unknown": WX})


def test_non_integer_offset_keeps_utc_recorder_hours():
    plant = Plant(19.2, 72.8, "Asia/Kolkata", 5000, 180, 20)
    midnight = datetime(2026, 1, 1, tzinfo=ZoneInfo(plant.timezone))
    first = midnight.astimezone(UTC) + HOUR / 2
    hourly = {first + i * HOUR: WX for i in range(24)}
    actual = {
        t: plant.clip(
            Hour(t, *plant.sun(t + HOUR / 2), WX).physical(direction(180, 20))
        )
        for t in hourly
    }
    cutoff = midnight.astimezone(UTC) + DAY
    assert list(clean_days(plant, hourly, actual, cutoff, {})) == [midnight.date()]
    del actual[first + 12 * HOUR]
    assert not clean_days(plant, hourly, actual, cutoff, {})


def _block(times, suffix=""):
    return {
        "time": [int(t.timestamp()) for t in times],
        **{
            name + suffix: [value] * len(times)
            for name, value in zip(weather.FIELDS, WX, strict=True)
        },
    }


def test_weather_interval_end_and_missing_fields():
    block = _block([START + i * HOUR for i in (1, 2, 3)])
    block["temperature_2m"][0] = float("nan")
    del block["cloud_cover"]
    block["shortwave_radiation"][1] = None
    block["direct_normal_irradiance"][2] = True
    assert weather.parse(block) == {START: (800, 700, 100, 15, 50, 7.2, 0)}
    assert weather.parse(_block([START + HOUR / 4]), step=HOUR / 4) == {START: WX}
    with pytest.raises(TypeError):
        weather.parse({})
    for invalid in (_block([START, START]), _block([START + HOUR / 2])):
        with pytest.raises(ValueError):
            weather.parse(invalid)


def test_weather_outage_keeps_cache_and_requests_only_previous_runs():
    config = SimpleNamespace(
        secondary_forecast_model=SOURCE, latitude=48.2, longitude=16.37
    )
    previous = {SOURCE: {START - HOUR: WX, START: WX}}
    end = START + DAY
    block = _block([START, START + HOUR, end, end + HOUR], "_previous_day1")
    with patch.object(
        weather, "fetch_json", side_effect=[TimeoutError(), {"hourly": block}]
    ) as fetch:
        results = weather.fetch_sources(
            config, START, end, archive=True, previous=previous
        )
    assert results == {SOURCE: {START: WX}, "ecmwf_ifs025": {START: WX, end - HOUR: WX}}
    assert fetch.call_count == 2
    for call in fetch.call_args_list:
        endpoint, params = call.args
        assert endpoint == weather.ARCHIVE
        assert params["timeformat"] == "unixtime" and params["timezone"] == "GMT"
        assert all(
            field.endswith("_previous_day1") for field in params["hourly"].split(",")
        )
        assert set(params) == {
            "latitude",
            "longitude",
            "models",
            "hourly",
            "start_date",
            "end_date",
            "timezone",
            "timeformat",
        }


def test_issued_forecasts_scored_only_after_completion_by_horizon():
    ledger, actual = {}, {}
    prior = {"a": 1, "b": 1}
    for i in range(6):
        stamp = START + i * DAY
        runs = {}
        for lead in (0, 1):
            values = [{"a": 2000, "b": 1000} if lead else {"a": 1000, "b": 2000}] * 24
            runs[str(lead)] = {
                "issued": int((stamp - lead * DAY).timestamp()),
                "start": int(stamp.timestamp()),
                "values": values,
            }
        ledger[stamp.astimezone(ZONE).date().isoformat()] = runs
        actual.update({stamp + h * HOUR: 1000 for h in range(24)})
    cutoff = START + 5 * DAY
    assert blend_weights(prior, ledger, actual, cutoff - HOUR, 0, 10000) == prior
    today = blend_weights(prior, ledger, actual, cutoff, 0, 10000)
    tomorrow = blend_weights(prior, ledger, actual, cutoff, 1, 10000)
    assert today["a"] > today["b"] > 0
    assert tomorrow["a"] < tomorrow["b"]
    assert sum(today.values()) == pytest.approx(1)
    assert blend_weights(prior, ledger, actual, cutoff + 23 * HOUR, 0, 10000) == today
    del actual[START + 10 * HOUR]
    assert blend_weights(prior, ledger, actual, cutoff, 0, 10000) == prior


def test_skill_only_compares_matching_provider_hours():
    ledger, actual = {}, {}
    prior = {"a": 1, "b": 1}
    for i in range(5):
        stamp = START + i * DAY
        # Both providers perform identically when measured side by side.
        # Bad predictions during an outage of "b" must not penalize "a".
        rows = [{"a": 1000, "b": 1000}] * 4 + [{"a": 7000}] * 4
        ledger[stamp.astimezone(ZONE).date().isoformat()] = {
            "0": {
                "start": int(stamp.timestamp()),
                "issued": int(stamp.timestamp()),
                "values": rows,
            }
        }
        actual.update({stamp + h * HOUR: 1000 for h in range(8)})
    cutoff = START + 5 * DAY
    weights = blend_weights(prior, ledger, actual, cutoff, 0, 10000)
    assert weights["a"] == weights["b"]
    for invalid in (-1, float("nan"), float("inf")):
        assert (
            blend_weights(prior, ledger, actual | {START: invalid}, cutoff, 0, 10000)
            == prior
        )


@pytest.mark.parametrize("lead", [0, 1])
def test_skill_accepts_sleeping_inverters_but_not_daylight_gaps(lead):
    prior = {"a": 0.5, "b": 0.5}
    ledger, actual = {}, {}
    for day in range(5):
        start = START + day * DAY
        rows = []
        for i in range(24):
            stamp = start + i * HOUR
            actual[stamp] = value = 1000 if SITE.sun(stamp + HOUR / 2)[0] > 0 else 0
            rows.append({"a": value, "b": value / 2})
        ledger[str(day)] = {
            str(lead): {"start": int(start.timestamp()), "values": rows}
        }

    def score(data):
        return blend_weights(
            prior, ledger, data, START + 5 * DAY, lead, SITE.peak, site=SITE
        )

    full = score(actual)
    assert full["a"] > full["b"]
    daylight = {t: v for t, v in actual.items() if v}
    assert score(daylight) == full
    assert score(daylight | {START: 500}) == prior
    del daylight[START + 12 * HOUR]
    assert score(daylight) == prior
    # Even unanimous zero forecasts cannot stand in for a missing noon reading.
    ledger["0"][str(lead)]["values"][12] = {"a": 0, "b": 0}
    assert score(daylight) == prior


def test_freezing_outage_needs_two_complete_days_and_recovers():
    hourly, actual = _sample(2)
    cold = {t: (*WX[:3], -2, *WX[4:]) for t in hourly}
    cutoff = START + 2 * DAY
    learner = train(SITE, [SOURCE], {SOURCE: hourly}, actual, cutoff)
    zero = dict.fromkeys(actual, 0)
    assert duration_factor(SITE, zero, {SOURCE: hourly}, learner, cutoff) == 1
    assert (
        duration_factor(
            SITE,
            actual | {t: 0 for t in actual if t >= START + DAY},
            {SOURCE: cold},
            learner,
            cutoff,
        )
        == 1
    )
    factor = duration_factor(SITE, zero, {SOURCE: cold}, learner, cutoff)
    assert 0 < factor < 1
    del zero[START + 12 * HOUR]
    assert duration_factor(SITE, zero, {SOURCE: cold}, learner, cutoff) == 1
    values, weights = {"a": 1500}, {"a": 0.25, "missing": 0.75}
    assert projected_power(values, weights, factor, -2, 0) == 1500 * factor
    assert projected_power(values, weights, factor, 6, 0) == 1500
    with pytest.raises(ValueError):
        projected_power({}, weights, 1, 20, 0)


def test_recent_ratio_requires_fresh_daylight_and_completed_samples():
    now = START + 12 * HOUR + timedelta(minutes=5)
    recent = {now - i * timedelta(minutes=5): 1000 for i in (1, 2, 3)}
    baseline = {START + 12 * HOUR - HOUR / 4: 1500, START + 12 * HOUR: 3000}
    assert nowcast_ratio(recent, baseline, now, 10000) == 0.5
    assert nowcast_ratio(recent, baseline, now + HOUR, 10000) is None
    assert nowcast_ratio(recent, {}, now, 10000) is None
    assert nowcast_ratio(recent | {now: 1000}, baseline, now, 10000) is None
    assert nowcast_ratio(recent | {min(recent): 15000}, baseline, now, 10000) is None
    del recent[now - timedelta(minutes=10)]
    assert (
        nowcast_ratio(
            recent | {now - timedelta(minutes=20): 1000}, baseline, now, 10000
        )
        is None
    )


@pytest.mark.parametrize("month,day,length", [(3, 29, 23), (10, 25, 25)])
def test_issued_snapshots_follow_local_days(month, day, length):
    start = datetime(2026, month, day, tzinfo=ZONE).astimezone(UTC)
    end = start + (length + 24) * HOUR
    inputs = {SOURCE: {start + i * HOUR: WX for i in range(length + 24)}}
    model = train(SITE, [SOURCE], {}, {}, start)
    power, snapshots = hour_predictions(
        SITE, model, inputs, {}, {}, start, start, end, 1
    )
    today, tomorrow = snapshots.values()
    assert len(today["0"]["values"]) == length
    assert len(tomorrow["1"]["values"]) == 24
    assert len(power) == length + 24
    _, late = hour_predictions(
        SITE, model, inputs, {}, {}, start, start + 12 * HOUR, end, 1
    )
    assert list(late) == [next(reversed(snapshots))]
    assert "1" in next(iter(late.values()))
    del inputs[SOURCE][start + 13 * HOUR]
    power, snapshots = hour_predictions(
        SITE, model, inputs, {}, {}, start, start, end, 1
    )
    assert not snapshots
    assert max(power) == start + 12 * HOUR


def test_quarter_hour_energy_and_power():
    watts = [0, 75, 4000, 7999, 8000, 2000, 0]
    hourly = {START + i * HOUR: v for i, v in enumerate(watts)}
    fine = quarter_hours(SITE, hourly)
    for t, mean in hourly.items():
        values = [fine[t + i * HOUR / 4] for i in range(4)]
        assert all(0 <= v <= SITE.limit for v in values)
        assert fmean(values) == mean
    end = START + len(watts) * HOUR
    points = as_points(fine, START + timedelta(minutes=3), end)
    assert len(points) == 4 * len(watts)
    assert sum(p.pv_energy_kwh for p in points) == pytest.approx(sum(watts) / 1000)
    assert {p.timestamp: p.pv_power_w for p in points} == fine
    with pytest.raises(ValueError, match="Missing adaptive forecast"):
        as_points({}, START, end)
