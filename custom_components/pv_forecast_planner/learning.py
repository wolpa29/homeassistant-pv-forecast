# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Private per-array learning state and shared site weather for HA."""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, datetime, time, timedelta
from functools import partial

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from . import const as c
from .history import capture, combine_history, history
from .pv.adaptive import HOUR, TRAINING_DAYS, Plant, train
from .pv.adaptive_weather import fetch_sources, providers
from .pv.prediction import as_points, hour_predictions, quarter_hours
from .pv.skill_weights import duration_factor, nowcast_ratio
from .recorder import async_read_power, async_read_recent
from .resolution import FineHistory
from .settings import digest
from .timeline import STEP, combine, from_points

_LOGGER = logging.getLogger(__name__)
DAY = timedelta(days=1)
_INVALID = (
    ArithmeticError,
    AttributeError,
    LookupError,
    OSError,
    TypeError,
    ValueError,
)


def learning_store(hass, entry):
    return Store(
        hass,
        1,
        f"{c.DOMAIN}.{entry.entry_id}.learning",
        private=True,
        atomic_writes=True,
    )


def weather_store(hass, entry):
    return Store(
        hass,
        1,
        f"{c.DOMAIN}.{entry.entry_id}.weather",
        private=True,
        atomic_writes=True,
    )


def _midnight(now, zone, offset=0):
    day = now.astimezone(zone).date() + offset * DAY
    return datetime.combine(day, time.min, zone).astimezone(UTC)


def _serialize(weather):
    return {
        src: [[int(t.timestamp()), *row] for t, row in series.items()]
        for src, series in weather.items()
    }


def _deserialize(data):
    from .pv.adaptive_weather import BOUNDS

    return {
        src: {
            datetime.fromtimestamp(t, UTC): tuple(values)
            for t, *values in rows
            if len(values) == len(BOUNDS)
            and all(lo <= v <= hi for v, (lo, hi) in zip(values, BOUNDS, strict=True))
        }
        for src, rows in data.items()
        if isinstance(rows, list) and len(rows) <= TRAINING_DAYS * 24
    }


def _load_ledger(rows):
    """Treat corrupted local snapshots as missing, never as training signals."""
    valid = {}
    for day, leads in rows.items():
        for lead, record in leads.items():
            items = record["values"]
            if (
                lead in ("0", "1")
                and 0 <= record["issued"] <= record["start"] + 3600
                and 0 < len(items) <= 26
                and all(all(0 <= v <= 1e9 for v in group.values()) for group in items)
            ):
                datetime.fromtimestamp(record["start"], UTC)
                valid.setdefault(day, {})[lead] = record
    return valid


def _site_days(archive, readings, zone, now):
    """Only compare a site run against simultaneous readings from every meter."""
    common = set.intersection(*(set(data) for data in readings))
    total = {t: sum(data[t] for data in readings) for t in common}
    return history(archive, total, zone, now)


class Learning:
    """The monitor path never changes any output of a user's imported model."""

    def __init__(self, hass, entry, arrays, cfg, *, registry=None):
        self.hass = hass
        self.config = arrays["primary"].config
        self.store = learning_store(hass, entry)
        self.fine = FineHistory(hass, entry, cfg.get(c.CONF_INFLUX_ENTRY, ""))
        self.weather_store = weather_store(hass, entry)
        self.models = providers(self.config.secondary_forecast_model)
        self.weather_key = digest(
            [1, self.config.latitude, self.config.longitude, self.models]
        )
        self.production = {}
        self.plants = {}
        self.keys = {}
        # A forecast comparison belongs to a physical meter. The candidate
        # scores, in contrast, belong to a particular model and geometry.
        self.meter_ids = {}
        self.history_keys = {}
        self.fit_keys = {}
        self._legacy_keys = {}
        self.legacy_curves = {}
        self._inactive = {}
        self._array_ids = set(arrays)
        self.ledger = {}
        self.archive = {}
        self.histories = {}
        self.actual = {}
        self.recorded = {}
        self.learners = {}
        self.factors = {}
        self.baseline = {}
        self.raw = {}
        self.products = []
        self.weather = {}
        self._day = None
        self._trained = set()
        self.cached_metadata = {}
        self._retry = {}
        self._weather_due = None
        self._dirty = False
        for key, a in arrays.items():
            data = cfg if key == "primary" else entry.subentries[key].data
            meter = data.get(c.CONF_PRODUCTION) or ""
            self.production[key] = meter
            identity = meter
            if meter and registry is not None and (sensor := registry.async_get(meter)):
                identity = sensor.id
            self.meter_ids[key] = identity
            planes = ()
            if data[c.CONF_MODEL_DIR] == c.ADAPTIVE_MODEL:
                if power := data.get(c.CONF_SECOND_PEAK):
                    planes = (
                        (
                            float(power),
                            float(data[c.CONF_SECOND_AZIMUTH]),
                            float(data[c.CONF_SECOND_TILT]),
                        ),
                    )
                conf = a.config
                self.plants[key] = Plant(
                    conf.latitude,
                    conf.longitude,
                    conf.timezone,
                    a.peak,
                    conf.panel_azimuth_deg,
                    conf.panel_tilt_deg,
                    float(data.get(c.CONF_INVERTER, 0)),
                    additional_planes=planes,
                )
            if meter or key in self.plants:
                inputs = [asdict(a.config), a.peak, self.plants.get(key)]
                extra = (
                    [self.fine.source]
                    if key in self.plants and self.fine.source
                    else []
                )
                if not planes:
                    self.legacy_curves[key] = digest([1, *inputs, meter, *extra])
                self.keys[key] = digest([2, *inputs, identity, planes, *extra])
            if meter:
                # Changing the requested number of days preserves past runs.
                standard = asdict(a.config)
                del standard["forecast_days"]
                self._legacy_keys[key] = digest(
                    [1, standard, a.peak, self.plants.get(key), meter]
                )
                self.history_keys[key] = digest(
                    [2, key, identity, self.config.timezone]
                )
                self.fit_keys[key] = digest(
                    [2, standard, a.peak, self.plants.get(key), planes, identity]
                )
                self.archive[key] = {}
                self.ledger[key] = {}
                self.actual[key] = {}
        self.site_archive = {}
        self.site_key = (
            digest(self.history_keys)
            if len(arrays) > 1 and all(self.production.values())
            else None
        )

    def _restore_comparisons(self, records):
        """Upgrade 0.8 keys once. Keep other meters separate when reconfiguring."""
        active = dict(self.history_keys)
        legacy = dict(self._legacy_keys)
        if self.site_key:
            active["total"] = self.site_key
            legacy["total"] = digest(self._legacy_keys)
        stored = records.pop("_inactive", {})
        allowed = self._array_ids | {"total"}
        if isinstance(stored, dict):
            self._inactive = {
                k: {
                    token: archive
                    for token, archive in rows.items()
                    if isinstance(archive, dict)
                }
                for k, rows in stored.items()
                if k in allowed and isinstance(rows, dict)
            }
        for key in records.keys() | active.keys():
            row = records.get(key, {})
            if not isinstance(row, dict):
                continue
            token = row.get("key")
            archive = row.get("archive")
            matches = key in active and token in (active[key], legacy[key])
            if not matches:
                if (
                    key in allowed
                    and isinstance(token, str)
                    and isinstance(archive, dict)
                    and archive
                ):
                    self._inactive.setdefault(key, {})[token] = archive
                if row:
                    self._dirty = True
                if key not in active:
                    continue
                parked = self._inactive.get(key, {})
                archive = parked.pop(active[key], None)
                if archive is None:
                    archive = parked.pop(legacy[key], None)
                if archive is not None:
                    self._dirty = True
            if not isinstance(archive, dict):
                continue
            if token != active[key]:
                self._dirty = True
            if key == "total":
                self.site_archive = archive
                continue
            self.archive[key] = archive
            legacy_fit = token == legacy[key] and not (
                key in self.plants and self.plants[key].additional_planes
            )
            if matches and (legacy_fit or row.get("fit") == self.fit_keys[key]):
                try:
                    self.ledger[key] = _load_ledger(row.get("ledger", {}))
                except _INVALID:
                    self._dirty = True
            else:
                # The former learner or inverter limit is no longer comparable.
                self._dirty = True

    async def async_load(self, zone):
        self.zone = zone
        await self.fine.async_load(self.plants, self.production, self.meter_ids)
        try:
            self._restore_comparisons(dict(await self.store.async_load() or {}))
            await self.async_save()
        except (*_INVALID, HomeAssistantError):
            _LOGGER.warning("Ignoring invalid PV learning cache")
        try:
            weather = await self.weather_store.async_load()
            if weather:
                if (
                    self.archive.keys() & self.plants.keys()
                    and weather.get("site") == self.weather_key
                ):
                    self.weather = await self.hass.async_add_executor_job(
                        _deserialize, weather["rows"]
                    )
                else:
                    await self.weather_store.async_remove()
        except (*_INVALID, HomeAssistantError):
            _LOGGER.warning("Ignoring invalid PV weather cache")

    async def async_save(self):
        if not self._dirty:
            return
        try:
            records = {
                k: {
                    "key": self.history_keys[k],
                    "fit": self.fit_keys[k],
                    "archive": a,
                    "ledger": self.ledger[k],
                }
                for k, a in self.archive.items()
            }
            if self.site_key and self.site_archive:
                records["total"] = {"key": self.site_key, "archive": self.site_archive}
            inactive = {key: rows for key, rows in self._inactive.items() if rows}
            if inactive:
                records["_inactive"] = inactive
            await self.store.async_save(records)
            self._dirty = False
        except (OSError, HomeAssistantError):
            _LOGGER.warning("Failed to save PV forecast history")

    async def _read(self, now, cutoff, keys):
        for key in keys:
            days = TRAINING_DAYS if key in self.plants else 61
            try:
                rows = await async_read_power(
                    self.hass, self.production[key], cutoff - days * DAY, cutoff
                )
            except (*_INVALID, HomeAssistantError, RuntimeError) as err:
                _LOGGER.debug("PV history unavailable (%s)", type(err).__name__)
                rows = {}
            if not rows or max(rows) < cutoff - DAY:
                self._retry[key] = now + 3 * HOUR
            else:
                self._retry.pop(key, None)
            if rows != self.recorded.get(key) or self._day != cutoff:
                self._trained.discard(key)
                self.actual[key] = rows
            # Keep the independent benchmark free of Influx training repairs.
            self.recorded[key] = rows
            self.histories[key] = await self.hass.async_add_executor_job(
                history, self.archive[key], rows, self.zone, now
            )
        if self.archive and all(self.production.values()):
            # For older installations retain only strictly matching individual
            # runs. New sites also have the actual first run for the whole site.
            total = combine_history([self.histories[k] for k in self.archive])
            if self.site_archive:
                joint = await self.hass.async_add_executor_job(
                    _site_days,
                    self.site_archive,
                    list(self.recorded.values()),
                    self.zone,
                    now,
                )
                days = {row["date"]: row for row in total}
                days.update({row["date"]: row for row in joint})
                total = [days[d] for d in sorted(days)]
            self.histories["total"] = total

    async def _archive_weather(self, cutoff):
        begin = cutoff - TRAINING_DAYS * DAY
        fresh = await self.hass.async_add_executor_job(
            partial(
                fetch_sources,
                self.config,
                begin,
                cutoff,
                archive=True,
                previous=self.weather,
            )
        )
        if fresh and fresh != self.weather:
            self._trained.clear()
            self.weather = fresh
            try:
                rows = await self.hass.async_add_executor_job(_serialize, fresh)
                await self.weather_store.async_save(
                    {"site": self.weather_key, "rows": rows}
                )
            except (OSError, HomeAssistantError):
                _LOGGER.warning("Could not save local weather cache")

    async def async_prepare_day(self, now, *, forecast):
        """One fit per completed local day. A cached start needs only the comparison."""
        if not self.keys:
            return
        cutoff = _midnight(now, self.zone)
        if self._day != cutoff:
            earliest = (now.astimezone(self.zone).date() - 60 * DAY).isoformat()
            for group in self._inactive.values():
                for token, archive in list(group.items()):
                    for day in list(archive):
                        if day < earliest:
                            del archive[day]
                            self._dirty = True
                    if not archive:
                        del group[token]
            self._trained.clear()
            self._weather_due = cutoff
            await self._read(now, cutoff, self.archive)
            self._day = cutoff
        elif missing := [key for key, retry in self._retry.items() if now >= retry]:
            await self._read(now, cutoff, missing)
        if not forecast:
            return
        if now >= self._weather_due and any(
            self.actual.get(k) or (self.fine.source and self.production[k])
            for k in self.plants
        ):
            await self._archive_weather(cutoff)
            complete = all(
                self.weather.get(model) and max(self.weather[model]) + HOUR >= cutoff
                for model in self.models
            )
            self._weather_due = (
                _midnight(now, self.zone, 1) if complete else now + 6 * HOUR
            )
        for key, plant in self.plants.items():
            if key in self._trained:
                continue
            self._trained.add(key)
            observed = self.recorded.get(key, {})
            if self.fine.source and self.production[key]:
                observed = await self.fine.async_enrich(
                    key, self.production[key], plant.peak, observed, cutoff
                )
                self.actual[key] = observed
            if not observed and key in self.learners and self.learners[key].days:
                self.factors[key] = 1.0
                continue
            try:
                fitted = await self.hass.async_add_executor_job(
                    train, plant, self.models, self.weather, observed, cutoff
                )
                self.factors[key] = duration_factor(
                    plant, observed, self.weather, fitted, cutoff
                )
                self.learners[key] = fitted
            except _INVALID as exc:
                _LOGGER.warning("PV training skipped (%s)", type(exc).__name__)
                self._trained.discard(key)

        await self.fine.async_save()

    def _forecast(self, now):
        conf = self.config
        end = _midnight(now, self.zone, conf.forecast_days)
        weather = fetch_sources(
            conf, now.replace(minute=0, second=0, microsecond=0) - HOUR, end + HOUR
        )
        results = {}
        cutoff = _midnight(now, self.zone)
        for key, plant in self.plants.items():
            try:
                model = self.learners.get(key) or train(
                    plant, self.models, {}, {}, cutoff
                )
                power, snapshots = hour_predictions(
                    plant,
                    model,
                    weather,
                    self.ledger.get(key, {}),
                    self.actual.get(key, {}),
                    cutoff,
                    now,
                    end,
                    self.factors.get(key, 1.0),
                )
                baseline = quarter_hours(plant, power, self.fine.shapes.get(key))
                curve = from_points(now, as_points(baseline, now, end))
                results[key] = (curve, baseline, snapshots)
            except _INVALID as exc:
                _LOGGER.debug("Adaptive forecast unavailable (%s)", type(exc).__name__)
        return results, list(weather)

    async def async_forecasts(self, now):
        if not self.plants:
            return {}
        curves, self.products = await self.hass.async_add_executor_job(
            self._forecast, now
        )
        results = dict.fromkeys(self.plants)
        for key, (curve, baseline, snapshots) in curves.items():
            self.cached_metadata.pop(key, None)
            self.baseline[key] = baseline
            self.raw[key] = curve
            results[key] = (self.keys[key], curve)
            if key not in self.ledger:
                continue
            ledger = self.ledger[key]
            for day, leads in snapshots.items():
                target = ledger.setdefault(day, {})
                for lead, row in leads.items():
                    if lead not in target:
                        target[lead] = row
                        self._dirty = True
            for day in sorted(ledger)[:-47]:
                del ledger[day]
                self._dirty = True
        return results

    def record_site(self, curves):
        """Freeze the first joint run, even if the roof was configured earlier."""
        if (
            not self.site_key
            or len(curves) != len(self.production)
            or not all(curves)
            or len({curve.generated_at for curve in curves}) != 1
        ):
            return
        try:
            combined = combine(curves)
        except ValueError:
            return
        self._record(self.site_archive, combined)

    def record(self, key, curve):
        if key in self.archive:
            self._record(self.archive[key], curve)

    def _record(self, archive, curve):
        def signature():
            return {
                (day, frozenset(values))
                for day, values in archive.items()
                if isinstance(values, dict)
            }

        before = signature()
        capture(
            archive,
            curve,
            self.zone,
            latitude=self.config.latitude,
            longitude=self.config.longitude,
        )
        if before != signature():
            self._dirty = True

    async def async_nowcast(self, arrays, now):
        """Correct up to 90 minutes from the original run, never from a previous correction."""
        changed = False
        for key, plant in self.plants.items():
            source = arrays[key]
            raw = self.raw.get(key)
            if not raw or not self.production[key]:
                continue
            recent = {}
            reference = self.baseline[key].get(
                now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0), 0
            )
            if reference > 0:
                try:
                    recent = await async_read_recent(
                        self.hass, self.production[key], now - 2 * STEP, now
                    )
                except (*_INVALID, HomeAssistantError, RuntimeError) as err:
                    _LOGGER.debug(
                        "Current PV readings unavailable (%s)", type(err).__name__
                    )
            if raw is not self.raw.get(key):
                continue
            ratio = nowcast_ratio(recent, self.baseline[key], now, plant.peak)
            curve = raw
            if ratio is not None:
                start = now.replace(
                    minute=now.minute // 15 * 15, second=0, microsecond=0
                )
                watts = {p.timestamp: p.pv_power_w for p in raw.forecast_points}
                for i in range(6):
                    t = start + i * STEP
                    if t in watts:
                        watts[t] = min(
                            plant.limit or plant.peak,
                            watts[t] * (1 + 0.8 * (ratio - 1) * (1 - i / 6)),
                        )
                end = raw.forecast_points[-1].timestamp + STEP
                curve = from_points(
                    raw.generated_at,
                    as_points(watts, raw.generated_at, end),
                )
            if curve != source.data:
                source.set_curve(curve)
                changed = True
        return changed

    def restore(self, key, curve, meta):
        self.raw[key] = curve
        self.baseline[key] = {p.timestamp: p.pv_power_w for p in curve.forecast_points}
        if isinstance(meta, dict) and meta.get("learning_mode") in (
            "adaptive",
            "physical",
        ):
            self.cached_metadata[key] = {
                k: v
                for k, v in meta.items()
                if k
                in {
                    "learning_status",
                    "learning_low_output",
                    "learning_model",
                    "learning_primary_half_life_days",
                    "learning_secondary_half_life_days",
                    "learning_mode",
                    "learning_days",
                    "learning_weather",
                    "learning_influx_hours",
                    "learning_influx_filled",
                    "learning_influx_profile_hours",
                }
                and type(v) in (str, int, float, bool)
            }

    def _stats(self, keys):
        # A new meter may still be waiting for its first completed hour.
        if any(
            self.production[k] and k in self.recorded and not self.recorded[k]
            for k in keys
        ):
            return {"production_statistics_missing": True}
        return {}

    def metadata(self, key):
        if key == "total" and len(self.production) == 1:
            key = "primary"
        if key == "total":
            if not all(self.production.values()):
                return {}
            return {
                "history_days": len(self.histories.get(key, [])),
                **self._stats(self.production),
            }
        if key not in self.keys:
            return {}
        out = {"history_days": len(self.histories.get(key, [])), **self._stats([key])}
        if key not in self.plants:
            return {
                **out,
                "learning_mode": "monitor",
                "learning_model": "xgboost",
                "learning_days": out["history_days"],
                "learning_status": "monitoring",
            }
        plant = self.plants[key]
        # An old snapshot must never supply different angles than the setup.
        out.update(learning_azimuth=plant.azimuth, learning_tilt=plant.tilt)
        if plant.additional_planes:
            out["learning_planes"] = [
                [
                    plant.peak - sum(p[0] for p in plant.additional_planes),
                    plant.azimuth,
                    plant.tilt,
                ],
                *map(list, plant.additional_planes),
            ]
        if key in self.cached_metadata:
            return {**self.cached_metadata[key], **out}
        if self.fine.source and self.production[key]:
            out["learning_influx_hours"] = self.fine.counts.get(
                key, len(self.fine.cache.get(key, {}))
            )
            out["learning_influx_filled"] = self.fine.repaired.get(key, 0)
            out["learning_influx_profile_hours"] = len(self.fine.shapes.get(key, {}))
        learner = self.learners.get(key)
        meter = self.production[key]
        days = learner.days if learner else 0
        if learner:
            for label, src in zip(("primary", "secondary"), self.models, strict=True):
                if (fit := learner.models.get(src)) and fit.beta:
                    out[f"learning_{label}_half_life_days"] = fit.half_life_days
        learned = learner and any(
            name.split("/")[0] in self.products and not name.endswith("/physics")
            for name in learner.weights
        )
        out.update(
            learning_mode="adaptive" if meter else "physical",
            learning_model="blend" if learned else "physics",
            learning_days=days,
        )
        if self.factors.get(key, 1.0) < 1:
            out["learning_low_output"] = True
        if self.products:
            out["learning_weather"] = (
                "blend" if len(self.products) > 1 else self.products[0]
            )
        if meter:
            if not self.actual.get(key):
                status = "no_data"
            elif not set(self.weather).intersection(self.products):
                status = "unavailable"
            else:
                status = "ready" if learned else "warming_up"
            out["learning_status"] = status
        return out
