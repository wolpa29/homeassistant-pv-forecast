# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Small, local PV models. All production and forecasts use mean watts, UTC starts."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from heapq import nsmallest
from statistics import fmean, median
from zoneinfo import ZoneInfo

from .physical_model import solar_position

HOUR = timedelta(hours=1)
# Bound the daily fit and nearest-neighbour search to a full seasonal cycle.
TRAINING_DAYS = 366
DEFAULT_HALF_LIFE = 60
LONG_HALF_LIFE = 120
METHODS = ("physics", "ridge", "knn")
# GHI, direct normal, diffuse horizontal, air temperature, cloud cover, wind (km/h), snowfall.
type Weather = tuple[float, float, float, float, float, float, float]
type Series = dict[datetime, Weather]
type Vector = tuple[float, ...]


def daylight_hour(elevation_deg: float) -> bool:
    """A missing hourly mean is a gap if the sun is up at the midpoint."""
    return elevation_deg > 0


@dataclass(frozen=True, slots=True)
class Plant:
    """One production meter and AC limit, with peak shared by all planes."""

    latitude: float
    longitude: float
    timezone: str
    peak: float
    azimuth: float
    tilt: float
    limit: float = 0
    # Keep the original string representation for legacy single-plane cache keys.
    additional_planes: tuple[tuple[float, float, float], ...] = field(
        default=(), repr=False
    )
    _extras: tuple[tuple[float, Vector], ...] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self):
        if not (
            0 < self.peak <= 1e9
            and 0 <= self.limit <= 1e9
            and 0 <= self.azimuth <= 360
            and 0 <= self.tilt <= 90
            and -90 <= self.latitude <= 90
            and -180 <= self.longitude <= 180
        ):
            raise ValueError("Invalid PV array")
        if (
            any(
                not (0 < power < self.peak and 0 <= azimuth <= 360 and 0 <= tilt <= 90)
                for power, azimuth, tilt in self.additional_planes
            )
            or sum(power for power, _, _ in self.additional_planes) >= self.peak
        ):
            raise ValueError("Invalid additional PV planes")
        object.__setattr__(
            self,
            "_extras",
            tuple(
                (power / self.peak, direction(azimuth, tilt))
                for power, azimuth, tilt in self.additional_planes
            ),
        )

    def baseline(self, hour: Hour, normal: Vector) -> float:
        """AC fraction of total peak. Each plane has its own irradiance and cell temperature."""
        primary = hour.physical(normal)
        total = primary
        for share, other in self._extras:
            total += share * (hour.physical(other) - primary)
        return min((self.limit or self.peak) / self.peak, max(0.0, total))

    def clip(self, fraction: float) -> float:
        return min(self.limit or self.peak, max(0.0, fraction * self.peak))

    def sun(self, t: datetime) -> tuple[float, float]:
        row = solar_position(t, self.latitude, self.longitude, self.timezone, 180, 0)
        return row["solar_elevation_deg"], row["solar_azimuth_deg"]


def direction(azimuth, tilt):
    a, b = math.radians(azimuth), math.radians(tilt)
    return math.sin(a) * math.sin(b), math.cos(a) * math.sin(b), math.cos(b)


@dataclass(slots=True)
class Hour:
    """One historical or forecast hour, with a precomputed solar vector."""

    stamp: datetime
    elevation: float
    bearing: float
    wx: Weather
    measured: float = 0
    vector: tuple = field(init=False)

    def __post_init__(self):
        self.vector = direction(self.bearing, 90 - self.elevation)

    def physical(self, normal) -> float:
        if self.elevation <= 0 or self.wx[0] <= 0:
            return 0.0
        g, dni, diffuse, air, _, wind, _ = self.wx
        # Beam on module plus isotropic sky diffuse and 20% ground reflection.
        beam = max(0.0, math.sumprod(self.vector, normal)) * dni
        irr = beam + diffuse * (1 + normal[2]) / 2 + 0.1 * g * (1 - normal[2])
        cell = air + irr / (25 + 6.84 * wind / 3.6)
        return max(0.0, 0.9 * irr / 1000 * (1 - 0.004 * (cell - 25)))

    def features(self, normal, site: Plant | None = None):
        g, dni, diffuse, air, cloud, _, _ = self.wx
        x, y, z = self.vector
        p = site.baseline(self, normal) if site else self.physical(normal)
        direct = min(1.0, max(0.0, (g - diffuse) / (g + 20)))
        # Overlapping positions learn local shade without a sharp bin boundary at north.
        sectors = tuple(
            p * direct * math.exp(5 * (x * a + y * b - 1)) for a, b in SECTORS
        )
        linear = (
            p,
            p * direct,
            p * z,
            p * (air - 15) / 20,
            p * cloud / 100,
            p * x,
            p * y,
            g / 1000,
            diffuse / 500,
            *sectors,
        )
        near = (
            x * 2.5,
            y * 2.5,
            z * 4,
            g / 175,
            diffuse / 130,
            dni / 350,
            air / 20,
            cloud / 70,
            p / 0.16,
        )
        return p, linear, near


SECTORS = [direction(a, 90)[:2] for a in range(0, 360, 45)]


def solve(rows):
    """Weighted ridge regression without an ML runtime. Positive diagonal prior."""
    n = len(rows[0][0])
    mat = [[float(i == j) * 1.5 for j in range(n + 1)] for i in range(n)]
    for x, y, w in rows:
        for i, v in enumerate(x):
            r = mat[i]
            q = w * v
            for j in range(i, n):
                r[j] += q * x[j]
            r[-1] += q * y
    for i in range(n):
        for j in range(i):
            mat[i][j] = mat[j][i]
    for i, r in enumerate(mat):
        p = r[i]
        for j in range(i, n + 1):
            r[j] /= p
        for k, s in enumerate(mat):
            if k != i:
                p = s[i]
                for j in range(i, n + 1):
                    s[j] -= p * r[j]
    return tuple(r[-1] for r in mat)


@dataclass(slots=True)
class Calibration:
    normal: tuple
    beta: Vector = ()
    neighbors: dict = field(default_factory=dict)
    half_life_days: int = DEFAULT_HALF_LIFE

    def predict(self, h: Hour, site: Plant) -> Vector:
        if h.elevation <= 0 or h.wx[0] <= 0:
            return (0.0, 0.0, 0.0)
        p, x, q = h.features(self.normal, site)
        base = site.clip(p)
        if not self.beta:
            return (base, base, base)
        linear = site.clip(p + math.sumprod(self.beta, x))
        # Search nearby sun directions only. Bound the effort at high latitudes.
        bucket = int(h.bearing // 30) % 12
        candidates = (
            (math.dist(q, t), y, w)
            for b in (bucket - 1, bucket, bucket + 1)
            for t, y, w in self.neighbors.get(b % 12, ())
        )
        near = nsmallest(24, candidates)
        if len(near) < 8:
            return base, linear, base
        total = offset = 0.0
        for dist, y, w in near:
            weight = w / (dist * dist + 0.09)
            total += weight
            offset += weight * y
        return (
            base,
            linear,
            site.clip(
                p
                + offset
                / total
                * min(1.0, 1.25 / (0.2 + median(d for d, _, _ in near)))
            ),
        )


def fit(
    rows,
    normal,
    cutoff,
    site: Plant | None = None,
    *,
    half_life_days: int = DEFAULT_HALF_LIFE,
):
    model = Calibration(normal, half_life_days=half_life_days)
    linear = []
    for h in rows:
        if h.elevation <= 0 or h.wx[0] < 5:
            continue
        # Train and apply both corrections relative to the same meter-side
        # baseline. Inverter clipping is not a learned loss at lower irradiance.
        p, x, q = h.features(normal, site)
        residual = max(-0.5, min(0.5, h.measured - p))
        weight = 2 ** (-((cutoff - h.stamp).days / half_life_days))
        linear.append((x, residual, weight))
        model.neighbors.setdefault(int(h.bearing // 30) % 12, []).append(
            (q, residual, weight**0.3)
        )
    if len(linear) >= 48:
        model.beta = solve(linear)
    return model


def clean_days(site, weather, actual, cutoff, solar):
    """Reject missing daylight, stuck sensors, and days dominated by downtime."""
    zone = ZoneInfo(site.timezone)
    daily = defaultdict(list)
    for t in actual:
        if t >= cutoff or t < cutoff - timedelta(days=TRAINING_DAYS):
            continue
        if t not in solar:
            solar[t] = site.sun(t + HOUR / 2)
        daily[t.astimezone(zone).date()].append(t)
    valid = {}
    for day, stamps in sorted(daily.items()):
        ts = sorted(stamps)
        midnight = datetime.combine(day, datetime.min.time(), zone).astimezone(UTC)
        end = datetime.combine(
            day + timedelta(days=1), datetime.min.time(), zone
        ).astimezone(UTC)
        if end > cutoff:
            continue
        first = datetime.fromtimestamp(
            math.ceil(midnight.timestamp() / 3600) * 3600, UTC
        )
        slots = [first + i * HOUR for i in range(math.ceil((end - first) / HOUR))]
        if any(
            t not in actual and daylight_hour(site.sun(t + HOUR / 2)[0]) for t in slots
        ):
            continue
        if any(
            not math.isfinite(actual[t])
            or not 0 <= actual[t] <= 1.35 * site.peak
            or (solar[t][0] < -6 and actual[t] > 0.005 * site.peak)
            for t in ts
        ):
            continue
        light = [t for t in ts if daylight_hour(solar[t][0])]
        if len(light) < 4 or any(t not in weather for t in light):
            continue
        group = [Hour(t, *solar[t], weather[t], actual[t] / site.peak) for t in light]
        # An operational outage must not become a permanent shade correction.
        if sum(r.measured for r in group) < max(
            0.03, 0.15 * sum(r.wx[0] for r in group) / 1000
        ):
            continue
        valid[day] = group
    return valid


@dataclass(slots=True)
class Learner:
    models: dict[str, Calibration]
    weights: dict[str, float]
    days: int = 0

    def forecast(self, site, stamp, inputs, online=None, *, step=HOUR):
        sun = site.sun(stamp + step / 2)
        forecasts = {}
        for src, wx in inputs.items():
            if src not in self.models:
                continue
            values = self.models[src].predict(Hour(stamp, *sun, wx), site)
            for name, value in zip(METHODS, values, strict=True):
                key = src + "/" + name
                if key in self.weights:
                    forecasts[key] = value
        if not forecasts:
            raise ValueError("No matching weather")
        weights = online or self.weights
        den = sum(weights.get(k, 0) for k in forecasts)
        if den <= 0:
            weights = self.weights
            den = sum(weights[k] for k in forecasts)
        return sum(weights.get(k, 0) * v for k, v in forecasts.items()) / den, forecasts


def _day_losses(model, site, day):
    """Mean absolute power error plus absolute energy bias, relative to peak."""
    predictions = [model.predict(h, site) for h in day]
    losses = []
    for result in zip(*predictions, strict=True):
        err = [p / site.peak - h.measured for p, h in zip(result, day, strict=True)]
        losses.append(fmean(map(abs, err)) + abs(fmean(err)))
    return losses


def _half_life(site, normal, earlier, boundary):
    """Select the decay before the separate method-scoring block starts."""
    # Limit extra fitting to mature sites. Require both recent and older
    # observations, and 14 complete, usable days within the last three weeks.
    if len(earlier) < LONG_HALF_LIFE + 14:
        return DEFAULT_HALF_LIFE
    dates = sorted(earlier)
    start = dates[-14]
    training = dates[:-14]
    ages = [(start - day).days for day in training]
    if (
        (boundary - start).days > 21
        or sum(age >= LONG_HALF_LIFE for age in ages) < 30
        or sum(age <= DEFAULT_HALF_LIFE for age in ages) < 30
    ):
        return DEFAULT_HALF_LIFE
    cutoff = datetime.combine(
        start, datetime.min.time(), ZoneInfo(site.timezone)
    ).astimezone(UTC)
    rows = [h for d in training for h in earlier[d]]
    standard = fit(rows, normal, cutoff, site)
    longer = fit(rows, normal, cutoff, site, half_life_days=LONG_HALF_LIFE)
    # A single weather event or outlier must not select the slower response.
    # Require gains in both weeks and no overall regression for either method.
    gains = []
    for week in (dates[-14:-7], dates[-7:]):
        base = []
        improvement = []
        for day in week:
            short = _day_losses(standard, site, earlier[day])[1:]
            long = _day_losses(longer, site, earlier[day])[1:]
            diff = tuple(a - b for a, b in zip(short, long, strict=True))
            gains.append(diff)
            base.append(fmean(short))
            improvement.append(fmean(diff))
        # Five wins in seven, at least 5% lower loss and 0.1% of peak.
        if (
            fmean(improvement) < max(0.001, 0.05 * fmean(base))
            or sum(v > 0 for v in improvement) < 5
        ):
            return DEFAULT_HALF_LIFE
    if any(fmean(method) < -1e-12 for method in zip(*gains, strict=True)):
        return DEFAULT_HALF_LIFE
    return LONG_HALF_LIFE


def train(
    site: Plant,
    sources: list[str],
    archive: dict[str, Series],
    actual: dict[datetime, float],
    cutoff: datetime,
) -> Learner:
    """Keep the most recent block outside the fit for estimates of forecast skill."""
    solar = {}
    days = {
        s: clean_days(site, w, actual, cutoff, solar)
        for s, w in archive.items()
        if s in sources and w
    }
    normal = direction(site.azimuth, site.tilt)
    if not days or max(map(len, days.values())) < 10:
        return Learner(
            {s: Calibration(normal) for s in sources},
            {s + "/physics": 1.0 for s in sources},
            max((len(v) for v in days.values()), default=0),
        )
    ref = max(days.values(), key=len)
    # Reserve the same date range for each source even if the archives have holes.
    boundary = sorted(ref)[-min(28, len(ref) // 3)]
    recent = (cutoff.astimezone(ZoneInfo(site.timezone)).date() - boundary).days <= 35
    scores = {}
    models = {}
    for src in sources:
        available = days.get(src, {})
        earlier = {d: group for d, group in available.items() if d < boundary}
        hold = [group for d, group in available.items() if d >= boundary]
        half_life = DEFAULT_HALF_LIFE
        if recent and len(hold) >= 14:
            half_life = _half_life(site, normal, earlier, boundary)
        rows = [h for group in available.values() for h in group]
        models[src] = fit(rows, normal, cutoff, site, half_life_days=half_life)
        training = [h for group in earlier.values() for h in group]
        if len(hold) < 5 or len(training) < 48:
            continue
        prior = fit(training, normal, cutoff, site, half_life_days=half_life)
        losses = [_day_losses(prior, site, day) for day in hold]
        for method, loss in zip(METHODS, zip(*losses, strict=True), strict=True):
            scores[src + "/" + method] = fmean(loss)
    weights = {k: (0.025 + loss) ** -3 for k, loss in scores.items()}
    for src in sources:
        if src + "/physics" not in weights:
            weights[src + "/physics"] = (
                min(weights.values(), default=1.0) * 0.25 if scores else 1.0
            )
    return Learner(models, weights, len(ref))
