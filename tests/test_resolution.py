# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Offline regression tests for measured quarter hours and the per-site cache."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from statistics import fmean
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.pv_forecast_planner import resolution
from custom_components.pv_forecast_planner.pv.adaptive import HOUR, TRAINING_DAYS, Plant
from custom_components.pv_forecast_planner.pv.prediction import quarter_hours

SITE = Plant(48, 16, "Europe/Vienna", 5000, 180, 30, limit=4000)
CUTOFF = datetime(2026, 6, 1, tzinfo=UTC)
DAY = timedelta(days=1)
FIVE = timedelta(minutes=5)
STEP = 3 * FIVE
METER = "sensor.roof_power"
SOURCE = {
    "api_version": "2",
    "url": "https://db.invalid",
    "org": "test",
    "bucket": "site",
    "token": "private-token",
}
QUARTERS = (400, 800, 1200, 1600)


def _hour(t, values=QUARTERS):
    """Use unequal 5-minute means so sampling just the first value would fail."""
    return {
        t + i * STEP + j * FIVE: mean + delta
        for i, mean in enumerate(values)
        for j, delta in enumerate((-100, 0, 100))
    }


def _days(n):
    return [CUTOFF - i * DAY + 10 * HOUR for i in range(1, n + 1)]


def test_learn_from_complete_hours_and_keep_recorder_means():
    hours = _days(6)
    readings = {k: v for t in hours for k, v in _hour(t).items()}
    # A single day with the opposite trend should not change the median profile.
    readings.update(_hour(hours[-1], QUARTERS[::-1]))
    complete = resolution._complete(readings, CUTOFF - 7 * DAY, CUTOFF, SITE.peak)
    assert complete[hours[0]] == QUARTERS
    recorder = {hours[0]: 1010}
    merged, shapes, count, repaired = resolution._enrich(
        complete, recorder, SITE.peak, CUTOFF
    )
    assert (count, repaired) == (6, 5)
    assert merged == {**dict.fromkeys(hours, 1000), hours[0]: 1010}
    assert recorder == {hours[0]: 1010}
    assert set(shapes) == {10}
    assert shapes[10] == pytest.approx((-0.6, -0.2, 0.2, 0.6))
    start = CUTOFF + 10 * HOUR
    predicted = quarter_hours(SITE, {start: 1000}, shapes)
    assert [predicted[start + i * STEP] for i in range(4)] == pytest.approx(
        [700, 900, 1100, 1300]
    )


@pytest.mark.parametrize("limit", [0, 4000])
def test_quarter_hours_keep_energy_and_inverter_limit(limit):
    site = replace(SITE, limit=limit)
    cap = limit or site.peak
    means = [0, 10, 1000, cap - 1, cap, 50, 0]
    power = {CUTOFF + i * HOUR: p for i, p in enumerate(means)}
    # Skewed profiles and rapid changes make naive clipping lose energy.
    shapes = {t.hour: (-0.9, -0.9, -0.9, 2.7) for t in power}
    points = quarter_hours(site, power, shapes)
    assert len(points) == 4 * len(power)
    assert min(points.values()) == 0 and max(points.values()) == cap
    for t, watts in power.items():
        assert fmean(points[t + i * STEP] for i in range(4)) == pytest.approx(watts)
    assert quarter_hours(site, power, {}) == quarter_hours(site, power)


@pytest.mark.parametrize("bad", [None, True, -1, float("nan"), float("inf"), 6751])
def test_incomplete_or_implausible_hours_are_not_filled(bad):
    start = CUTOFF - HOUR
    readings = _hour(start)
    readings[start + FIVE] = bad
    assert not resolution._complete(readings, start, CUTOFF, SITE.peak)
    del readings[start + FIVE]
    # An off-grid reading cannot replace a missing 5-minute interval.
    readings[start + FIVE / 2] = 1000
    assert not resolution._complete(readings, start, CUTOFF, SITE.peak)


def test_closed_hours_only_and_no_future_influence():
    start = CUTOFF - HOUR
    readings = _hour(start - HOUR) | _hour(start) | _hour(CUTOFF)
    assert resolution._complete(readings, start, CUTOFF, SITE.peak) == {start: QUARTERS}
    assert not resolution._complete(readings, start, CUTOFF - FIVE, SITE.peak)

    # Four usable days cannot become five by looking at future, stale, dim,
    # seasonally different or mismatched samples.
    hours = _days(4)
    other = hours[-1]
    stale = other - TRAINING_DAYS * DAY
    future = hours[0] + DAY
    winter = other - 180 * DAY
    dark = other - DAY
    conflict = other - 2 * DAY
    history = dict.fromkeys([*hours, stale, future, winter, conflict], QUARTERS)
    history[dark] = (5, 10, 15, 20)
    merged, shapes, count, repaired = resolution._enrich(
        history, {conflict: 2600}, SITE.peak, CUTOFF
    )
    assert not shapes and (count, repaired) == (6, 6)
    assert stale not in merged and future not in merged
    assert merged[conflict] == 2600
    # The same season last year is useful, even if a recent sample was missing.
    history[hours[0] - 365 * DAY] = QUARTERS
    assert 10 in resolution._enrich(history, {conflict: 2600}, SITE.peak, CUTOFF)[1]


def test_corrupt_cached_hours_are_ignored():
    t = CUTOFF - HOUR
    valid = [int(t.timestamp()), *QUARTERS]
    bad_time = int(CUTOFF.timestamp())
    invalid = [
        None,
        valid[:-1],
        [bad_time + 1, *QUARTERS],
        [bad_time, 0, 0, 0, -1],
        [bad_time, 0, True, 0, 0],
        [bad_time, 7000, 100, 100, 100],
        [bad_time, 1000, float("nan"), 100, 500],
    ]
    assert resolution._clean_cache([valid, *invalid], SITE.peak) == {t: QUARTERS}
    assert not resolution._clean_cache([valid] * (TRAINING_DAYS * 24 + 1), SITE.peak)


@pytest.mark.parametrize("failure", ["read", "structure", "hours"])
def test_unreadable_cache_still_allows_backfill(failure):
    """A broken store cannot disable the configured source or suppress a full retry."""
    hass = SimpleNamespace(async_add_executor_job=asyncio.to_thread)
    store = AsyncMock()
    with patch.object(resolution, "fine_store", return_value=store):
        target = resolution.FineHistory(hass, SimpleNamespace(), SOURCE)
    if failure == "read":
        store.async_load.side_effect = OSError
    elif failure == "structure":
        store.async_load.return_value = ["invalid"]
    else:
        store.async_load.return_value = {
            "roof": {
                "tag": resolution.digest([target.source, METER, SITE.peak]),
                "hours": [["invalid"]],
                "checked": int(CUTOFF.timestamp()),
            }
        }
    t = CUTOFF - HOUR
    with patch.object(resolution, "async_read_influx", return_value=_hour(t)) as read:
        asyncio.run(target.async_load({"roof": SITE}, {"roof": METER}))
        result = asyncio.run(target.async_enrich("roof", METER, SITE.peak, {}, CUTOFF))
        read.assert_awaited_once_with(
            hass, SOURCE, METER, CUTOFF - TRAINING_DAYS * DAY, CUTOFF
        )
        assert result == {t: 1000}
        asyncio.run(target.async_save())
        saved = store.async_save.await_args.args[0]["roof"]
        assert saved["hours"] == [[int(t.timestamp()), *QUARTERS]]
        assert saved["checked"] == int(CUTOFF.timestamp())


def test_meter_cache_reload_incremental_refresh_and_outage(tmp_path):
    asyncio.run(_cache_lifecycle(tmp_path))


async def _cache_lifecycle(path):
    hass = HomeAssistant(str(path))
    entry = SimpleNamespace(entry_id="local")
    hours = _days(5)
    rows = {k: v for t in hours for k, v in _hour(t).items()}
    recorder = {hours[0]: 1000}

    async def load(meter=METER, source=SOURCE, plant=SITE):
        history = resolution.FineHistory(hass, entry, source)
        await history.async_load({"roof": plant}, {"roof": meter})
        return history

    async def enrich(history, end=CUTOFF):
        return await history.async_enrich("roof", METER, SITE.peak, recorder, end)

    try:
        # An empty Influx response leaves Recorder intact and allows a full retry.
        with patch.object(
            resolution, "async_read_influx", side_effect=[{}, rows, {}, rows]
        ) as read:
            first = await load()
            assert await enrich(first) == recorder
            assert not first.checked and not first.shapes["roof"]
            merged = await enrich(first)
            assert len(merged) == 5 and first.repaired["roof"] == 4
            assert read.await_count == 2
            read.assert_awaited_with(
                hass, SOURCE, METER, CUTOFF - TRAINING_DAYS * DAY, CUTOFF
            )
            await first.async_save()
            stored = await first.store.async_load()
            assert len(stored["roof"]["hours"]) == 5
            assert all(len(row) == 5 for row in stored["roof"]["hours"])
            assert METER not in str(stored) and SOURCE["url"] not in str(stored)
            assert SOURCE["token"] not in str(stored)

            # A new instance restores the saved quarter means without reading Influx.
            restored = await load(source=SOURCE | {"token": "replacement"})
            assert await enrich(restored) == merged
            assert restored.shapes == first.shapes and read.await_count == 2

            # During an outage, use the valid cache but do not advance its watermark.
            assert await enrich(restored, CUTOFF + DAY) == merged
            read.assert_awaited_with(
                hass,
                SOURCE | {"token": "replacement"},
                METER,
                CUTOFF - DAY,
                CUTOFF + DAY,
            )
            assert restored.checked["roof"] == CUTOFF
            assert await enrich(restored, CUTOFF + DAY) == merged
            assert read.await_count == 4
            await restored.async_save()

            # An unrelated meter must never inherit the old profile or checked date.
            for change in (
                {"meter": "sensor.new"},
                {"source": SOURCE | {"bucket": "other"}},
                {"source": SOURCE | {"measurement": "new"}},
                {"plant": replace(SITE, peak=8000)},
                {"source": None},
            ):
                await first.store.async_save(stored)
                replacement = await load(**change)
                assert not replacement.cache and not replacement.checked
                assert not await replacement.store.async_load()
            disabled = await load(source=None)
            assert await enrich(disabled) == recorder
            assert read.await_count == 4
    finally:
        await hass.async_stop(force=True)
