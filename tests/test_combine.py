"""Site forecast arithmetic and per-refresh weather reuse, entirely offline."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.pv_forecast_planner.pv import forecast
from custom_components.pv_forecast_planner.pv.forecast import (
    PvForecastConfig,
    PvForecastPoint,
    PvForecastResult,
    create_pv_forecast,
)
from custom_components.pv_forecast_planner.timeline import (
    STEP,
    combine,
    decode,
    encode,
    window,
)

START = datetime(2026, 6, 1, 10, tzinfo=UTC)
VIENNA = ZoneInfo("Europe/Vienna")


def curve(start, powers, factor=0.9, elapsed=timedelta()):
    points = tuple(
        PvForecastPoint(start + STEP * i, watts, watts * factor)
        for i, watts in enumerate(powers)
    )
    energy = (sum(powers) - powers[0] * (elapsed / STEP)) / 4000
    return PvForecastResult(
        start + elapsed,
        start,
        powers[0],
        powers[0] * factor,
        energy,
        energy * factor,
        points,
    )


def test_different_start_and_end_and_partial_first_slot():
    # Yesterday's saved forecast overlaps a fresh one for two slots.
    roof = curve(START - 96 * STEP, [50] * 96 + [1000, 4000], factor=0.8)
    carport = curve(START, [2000, 1000, 750], elapsed=timedelta(minutes=7, seconds=30))
    total = combine([roof, carport])
    assert total == combine([carport, roof])
    assert total.generated_at == carport.generated_at
    assert total.current_slot == START
    assert total.current_power_w == 3000
    assert total.safe_current_power_w == 2600
    assert total.forecast_points == (
        PvForecastPoint(START, 3000, 2600),
        PvForecastPoint(START + STEP, 5000, 4100),
    )
    assert total.total_energy_kwh == pytest.approx(1.625)
    assert total.safe_total_energy_kwh == pytest.approx(1.35)
    assert decode(encode(total, "config"), "config") == total
    view = window(total, total.generated_at, VIENNA, 2)
    assert view.partial and view.today is None and view.end == START + 2 * STEP
    assert view.remaining == total.total_energy_kwh


def test_three_arrays_peak_is_highest_simultaneous_output():
    roof = curve(START, [5000, 1000] + [0] * 46)
    carport = curve(START, [0, 4500] + [0] * 46)
    shed = curve(START, [100, 200] + [0] * 46, elapsed=timedelta(minutes=5))
    total = combine([roof, carport, shed])
    view = window(total, total.generated_at, VIENNA, 1)
    assert view.power == 5100
    assert view.peak == 5700 and view.peak_time == START + STEP
    assert view.today == pytest.approx(2.275)
    assert not view.partial


def test_repeated_autumn_hour_uses_utc_in_both_arrays():
    first = datetime(2026, 10, 25, 0, tzinfo=UTC)
    second = first + timedelta(hours=1)
    local = second.astimezone(VIENNA)
    assert local.fold == 1 and local.hour == first.astimezone(VIENNA).hour
    roof = curve(first, [100, 200, 300, 400, 500])
    carport = curve(second, [20])
    # Represent the later hour in local time, including the UTC offset.
    carport = replace(
        carport,
        generated_at=local,
        current_slot=local,
        forecast_points=(replace(carport.forecast_points[0], timestamp=local),),
    )
    total = combine([roof, carport])
    assert total.generated_at == total.current_slot == second
    assert total.forecast_points == (PvForecastPoint(second, 520, 468),)


def test_refuse_empty_disjoint_and_broken_arrays():
    roof = curve(START, [500, 300, 100])
    assert combine([roof]) == roof
    with pytest.raises(ValueError):
        combine([])
    with pytest.raises(ValueError):
        combine([roof, curve(START + 3 * STEP, [100])])
    with pytest.raises(ValueError):
        combine([roof, replace(roof, forecast_points=roof.forecast_points[::2])])
    with pytest.raises(ValueError):
        combine([roof, curve(START, [100, -1])])


SITE = PvForecastConfig(
    model_dir="example",
    latitude=48.2,
    longitude=16.3,
    timezone="Europe/Vienna",
    panel_azimuth_deg=180,
    panel_tilt_deg=35,
    forecast_days=1,
    safe_forecast_factor=0.9,
    secondary_forecast_model="icon_eu",
)


def model(schema):
    return SimpleNamespace(
        feature_schema_version=schema,
        observed_peak_w=5000,
        feature_columns=["forecast_shortwave_radiation"],
        predict=lambda matrix: [row[0] for row in matrix],
    )


def weather(**params):
    panel = params["panel"]
    watts = 500 if not panel else 500 + panel["azimuth"]
    return {START: {"shortwave_radiation": watts, "global_tilted_irradiance": watts}}


@pytest.mark.parametrize("schema", [1, 2])
def test_shared_weather_scope_and_panel_geometry(schema):
    cache = {}
    east = replace(SITE, panel_azimuth_deg=90)
    with (
        patch.object(forecast, "get_model", return_value=model(schema)),
        patch.object(
            forecast, "fetch_open_meteo_forecast", side_effect=weather
        ) as fetch,
    ):

        def run(site):
            return create_pv_forecast(site, now=START, weather_cache=cache)

        assert run(SITE).current_power_w == 500
        assert run(replace(SITE, safe_forecast_factor=0.5)).safe_current_power_w == 250
        assert fetch.call_count == 2
        assert run(east).current_power_w == (500 if schema == 1 else 410)
        assert fetch.call_count == (2 if schema == 1 else 4)
        run(replace(east, panel_tilt_deg=15))
        count = 2 if schema == 1 else 6
        assert fetch.call_count == count
        run(replace(SITE, secondary_forecast_model="gfs_global"))
        assert fetch.call_count == count + 1
        run(replace(SITE, latitude=49))
        run(replace(SITE, forecast_days=2))
        assert fetch.call_count == count + 5
        create_pv_forecast(SITE, now=START, weather_cache={})
        create_pv_forecast(SITE, now=START)
        assert fetch.call_count == count + 9


def test_network_outage_is_shared_only_within_the_same_refresh():
    cache = {}
    with (
        patch.object(forecast, "get_model", return_value=model(1)),
        patch.object(
            forecast, "fetch_open_meteo_forecast", side_effect=OSError
        ) as fetch,
    ):
        for azimuth in (90, 180, 270):
            with pytest.raises(OSError):
                create_pv_forecast(
                    replace(SITE, panel_azimuth_deg=azimuth),
                    now=START,
                    weather_cache=cache,
                )
        assert fetch.call_count == 1
        fetch.side_effect = weather
        assert (
            create_pv_forecast(SITE, now=START, weather_cache={}).current_power_w == 500
        )
        assert fetch.call_count == 3
