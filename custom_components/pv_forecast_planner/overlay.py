# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Issued quarter-hours and permission-checked power and battery history."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from statistics import fmean

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .pv.forecast import floor_to_interval
from .recorder import async_read_battery, async_read_intervals
from .timeline import STEP

_LOGGER = logging.getLogger(__name__)
MAX_PAST_HOURS = 7 * 24
_RETENTION = timedelta(hours=MAX_PAST_HOURS)
_MAX_POINTS = _RETENTION // STEP + 1  # Includes the active quarter hour.
_CACHE_TTL = timedelta(minutes=3)


def trace_store(hass, entry):
    return Store(
        hass, 1, f"{DOMAIN}.{entry.entry_id}.trace", private=True, atomic_writes=True
    )


def _valid(value):
    return type(value) in (float, int) and math.isfinite(value) and 0 <= value


def _total(values):
    return round(sum(values), 1) if values and all(_valid(x) for x in values) else None


class Trace:
    """Archive what was displayed, independent of later weather refreshes."""

    def __init__(self, hass, entry, production, meter_ids=None):
        self.hass = hass
        self.store = trace_store(hass, entry)
        self.production = production
        self.meter_ids = meter_ids or production
        self.points = {k: {} for k in production}
        self.actual = OrderedDict()
        self._lock = asyncio.Lock()
        self._seen = None
        self._rewrite = False

    async def async_load(self, now):
        slot = floor_to_interval(now.astimezone(UTC), 15)
        earliest = (slot - _RETENTION).timestamp()
        try:
            raw = await self.store.async_load() or {}
            for key, points in self.points.items():
                saved = raw.get(key, {})
                if "meter_id" in saved:
                    if saved["meter_id"] != self.meter_ids[key]:
                        continue
                elif saved.get("meter") != self.production[key]:
                    continue
                else:
                    self._rewrite = True
                for row in saved.get("values", [])[-_MAX_POINTS:]:
                    if not isinstance(row, list) or len(row) not in (2, 3):
                        continue
                    # Older traces have an extra column. Preserve issued watts.
                    self._rewrite |= len(row) == 3
                    stamp, power = row[:2]
                    if type(stamp) is not int or stamp % 900 or not _valid(power):
                        continue
                    if earliest <= stamp <= slot.timestamp():
                        points[datetime.fromtimestamp(stamp, UTC)] = power
        except (
            OSError,
            HomeAssistantError,
            ValueError,
            TypeError,
            AttributeError,
            OverflowError,
        ):
            _LOGGER.warning("Ignoring invalid PV chart history")

    async def async_capture(self, arrays, now, *, refresh=False):
        slot = floor_to_interval(now.astimezone(UTC), 15)
        if not refresh and slot == self._seen:
            return
        self._seen = slot
        changed = self._rewrite
        for key, source in arrays.items():
            view = source.view
            if not view or view.current_slot != slot:
                continue
            points = self.points[key]
            power = round(view.power, 1)
            if points.get(slot) == power:
                continue
            points[slot] = power
            self.points[key] = {
                t: v for t, v in points.items() if slot - _RETENTION <= t <= slot
            }
            changed = True
        if changed:
            try:
                await self.store.async_save(
                    {
                        k: {
                            "meter": self.production[k],
                            "meter_id": self.meter_ids[k],
                            "values": [
                                [int(t.timestamp()), v] for t, v in data.items()
                            ],
                        }
                        for k, data in self.points.items()
                    }
                )
                self._rewrite = False
            except (OSError, HomeAssistantError):
                self._rewrite = True
                _LOGGER.warning("Could not save PV chart history")

    async def _read_actual(self, meter, start, end, *, battery=False):
        if not meter:
            return {}
        key = (meter, battery)
        now = dt_util.utcnow()
        if cached := self.actual.get(key):
            since, until, created, means = cached
            # Recorder compiles the last five-minute mean after the slot changes.
            # Do not keep a just-incomplete tail across the card's retry.
            ttl = _CACHE_TTL
            if end - STEP not in means and created < end + timedelta(minutes=2):
                ttl = timedelta(seconds=15)
            if since <= start and until == end and now - created < ttl:
                # A narrower request uses only its own time slots below.
                self.actual.move_to_end(key)
                return means
        read = async_read_battery if battery else async_read_intervals
        try:
            rows = await read(self.hass, meter, start, end)
        except (OSError, RuntimeError, ValueError, TypeError, HomeAssistantError):
            rows = {}
        means = {}
        for i in range((end - start) // STEP):
            t = start + i * STEP
            values = [rows.get(t + j * STEP / 3) for j in range(3)]
            if all(_valid(v) for v in values):
                means[t] = fmean(values)
        self.actual[key] = (start, end, now, means)
        self.actual.move_to_end(key)
        # Cards can select different battery and grid sensors.
        if len(self.actual) > len(self.production) + 4:
            self.actual.popitem(last=False)
        return means

    async def async_overlay(
        self, key, past_hours=24, battery_entity=None, grid_entity=None
    ):
        """Completed UTC slots with optional battery % and grid import W."""
        keys = list(self.production) if key == "total" else [key]
        end = floor_to_interval(dt_util.utcnow(), 15)
        start = end - timedelta(hours=past_hours)
        async with self._lock:
            readings = [
                await self._read_actual(self.production[k], start, end) for k in keys
            ]
            battery = await self._read_actual(battery_entity, start, end, battery=True)
            grid = await self._read_actual(grid_entity, start, end)
        rows = []
        for i in range((end - start) // STEP):
            t = start + i * STEP
            actual = _total([values.get(t) for values in readings])
            forecast = _total([self.points[k].get(t) for k in keys])
            row = [t.isoformat(), actual, forecast]
            # Grid import always occupies column five, even without a battery.
            if battery_entity is not None or grid_entity is not None:
                soc = battery.get(t)
                row.append(round(soc, 2) if soc is not None else None)
            if grid_entity is not None:
                watts = grid.get(t)
                row.append(round(watts, 1) if watts is not None else None)
            rows.append(row)
        return {"points": rows}
