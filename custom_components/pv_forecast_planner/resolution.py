# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Use measured intra-hour production without changing hourly forecast energy."""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from statistics import fmean, median

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from . import const as c
from .influx import async_read_influx
from .pv.adaptive import HOUR, TRAINING_DAYS
from .settings import digest

_LOGGER = logging.getLogger(__name__)
FIVE = timedelta(minutes=5)
DAY = timedelta(days=1)


def fine_store(hass, entry):
    return Store(
        hass,
        1,
        f"{c.DOMAIN}.{entry.entry_id}.intervals",
        private=True,
        atomic_writes=True,
    )


def _valid(value, peak):
    return (
        type(value) in (float, int)
        and math.isfinite(value)
        and 0 <= value <= peak * 1.35
    )


def _complete(rows, start, end, peak):
    """Keep 12 distinct, valid five-minute windows. No zero filling or forward fill."""
    output = {}
    for t in rows:
        if t.minute or t.second or t.microsecond or t < start or t + HOUR > end:
            continue
        values = [rows.get(t + i * FIVE) for i in range(12)]
        if all(_valid(x, peak) for x in values):
            output[t] = tuple(
                round(fmean(values[i : i + 3]), 3) for i in range(0, 12, 3)
            )
    return output


def _clean_cache(rows, peak):
    cleaned = {}
    if not isinstance(rows, list) or len(rows) > TRAINING_DAYS * 24:
        return cleaned
    for row in rows:
        if not isinstance(row, list) or len(row) != 5:
            continue
        stamp, *q = row
        if (
            type(stamp) is int
            and 0 <= stamp < 4102444800
            and stamp % 3600 == 0
            and all(_valid(w, peak) for w in q)
        ):
            cleaned[datetime.fromtimestamp(stamp, UTC)] = tuple(q)
    return cleaned


def _enrich(history, hourly, peak, cutoff):
    """Prefer Recorder's time-weighted mean. Use Influx only for holes and shape."""
    samples = defaultdict(list)
    merged = hourly.copy()
    matched = 0
    repaired = 0
    for t, quarters in history.items():
        if t + HOUR > cutoff or t < cutoff - TRAINING_DAYS * DAY:
            continue
        mean = fmean(quarters)
        if t in hourly:
            # Exports may have uneven cadence, stale series or a unit change.
            if not _valid(hourly[t], peak) or abs(hourly[t] - mean) > max(
                0.025 * peak, 0.2 * mean
            ):
                continue
        else:
            merged[t] = mean
            repaired += 1
        matched += 1
        if mean < peak * 0.03:
            continue
        # Same UTC hour on nearby days matches solar time through DST changes.
        age = (cutoff - t).days
        if min(age, abs(365 - age)) <= 45:
            samples[t.hour].append(tuple(q / mean - 1 for q in quarters))
    shape = {}
    for hour, rows in samples.items():
        if len(rows) < 5:
            continue
        offsets = [median(col) for col in zip(*rows, strict=True)]
        center = fmean(offsets)
        shape[hour] = tuple(v - center for v in offsets)
    return merged, shape, matched, repaired


class FineHistory:
    """One bounded private cache per site. Keep only the four quarter means."""

    def __init__(self, hass, entry, source):
        self.hass = hass
        self.store = fine_store(hass, entry)
        # A token rotation must not discard a valid series. Neither the cache
        # nor the forecast fingerprints depend on a password or access token.
        self._connection = source
        self.source = (
            digest(
                {
                    k: source.get(k)
                    for k in (
                        "api_version",
                        "url",
                        "org",
                        "bucket",
                        "database",
                        "measurement",
                        "unit_column",
                    )
                }
            )
            if source
            else ""
        )
        self.cache = {}
        self.loaded = {}
        self.shapes = {}
        self.counts = {}
        self.repaired = {}
        self.checked = {}
        self._changed = False

    async def async_load(self, plants, meters, identities=None):
        # A cache read failure must not disable the user's configured data source.
        self.loaded = {
            key: digest([self.source, (identities or meters)[key], plant.peak])
            for key, plant in plants.items()
            if self.source and meters.get(key)
        }
        try:
            rows = await self.store.async_load() or {}
            if not isinstance(rows, dict):
                return
            for key, tag in self.loaded.items():
                record = rows.get(key, {})
                old_tag = digest([self.source, meters[key], plants[key].peak])
                if isinstance(record, dict) and record.get("tag") in (tag, old_tag):
                    if record["tag"] != tag:
                        self._changed = True
                    hours = record.get("hours")
                    self.cache[key] = await self.hass.async_add_executor_job(
                        _clean_cache, hours, plants[key].peak
                    )
                    # Preserve valid hours but re-fetch the full range after corruption.
                    if not isinstance(hours, list) or len(hours) != len(
                        self.cache[key]
                    ):
                        continue
                    checked = record.get("checked")
                    if type(checked) is int and 0 < checked < 4102444800:
                        self.checked[key] = datetime.fromtimestamp(checked, UTC)
            if self._changed or set(rows) != set(self.cache):
                self._changed = True
                await self.async_save()
        except (ValueError, TypeError, HomeAssistantError, OSError):
            _LOGGER.warning("Ignoring invalid PV interval cache")

    async def async_save(self):
        if not self._changed:
            return
        try:
            if not self.cache:
                await self.store.async_remove()
            else:
                await self.store.async_save(
                    {
                        key: {
                            "tag": self.loaded[key],
                            "checked": int(self.checked[key].timestamp())
                            if key in self.checked
                            else None,
                            "hours": [
                                [int(t.timestamp()), *q] for t, q in rows.items()
                            ],
                        }
                        for key, rows in self.cache.items()
                    }
                )
            self._changed = False
        except (OSError, HomeAssistantError):
            _LOGGER.warning("Could not save PV interval cache")

    async def async_enrich(self, key, meter, peak, actual, cutoff):
        if not self.source or not meter or key not in self.loaded:
            return actual
        begin = cutoff - TRAINING_DAYS * DAY
        past = self.cache.get(key, {})
        checked = self.checked.get(key)
        if not checked or checked != cutoff:
            first = begin
            if checked and begin <= checked < cutoff:
                first = max(begin, checked - DAY)
            rows = await async_read_influx(
                self.hass, self._connection, meter, first, cutoff
            )
            new = await self.hass.async_add_executor_job(
                _complete, rows, first, cutoff, peak
            )
            past = {t: q for t, q in past.items() if begin <= t and t + HOUR <= cutoff}
            past.update(new)
            # A failed first connection must be able to backfill after recovery.
            if rows or past:
                self.cache[key] = past
                if rows:
                    self.checked[key] = cutoff
                self._changed = True
        result, shape, count, filled = await self.hass.async_add_executor_job(
            _enrich, past, actual, peak, cutoff
        )
        self.shapes[key] = shape
        self.counts[key] = count
        self.repaired[key] = filled
        return result
