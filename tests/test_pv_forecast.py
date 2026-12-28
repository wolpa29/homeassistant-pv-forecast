"""Offline regression checks for the pure-Python forecast and bundled model."""

import json
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

COMPONENT = (
    Path(__file__).resolve().parents[1] / "custom_components/pv_forecast_planner"
)
sys.path.insert(0, str(COMPONENT))
from pv import forecast, weather
from pv.features import build_feature_matrix, build_feature_rows
from pv.forecast import PvForecastConfig, create_pv_forecast, get_model, validate_model
from pv.model import model_checksum, model_fingerprint

START = datetime(2026, 6, 1, 10, tzinfo=UTC)
SITE = {
    "latitude": 48.2082,
    "longitude": 16.3738,
    "timezone": "Europe/Vienna",
    "panel_azimuth_deg": 350.0,
    "panel_tilt_deg": 45.0,
}


def write_model(path, schema=1, power=1200):
    """Minimal numeric tree with a threshold sensitive to float32 precision."""
    tree = {
        "left_children": [1, -1, -1],
        "right_children": [2, -1, -1],
        "split_indices": [0, 0, 0],
        "split_conditions": [0.1, 100, power],
        "default_left": [1, 0, 0],
        "split_type": [0, 0, 0],
    }
    model = {
        "learner": {
            "learner_model_param": {"base_score": "[0]", "num_feature": "1"},
            "objective": {"name": "reg:squarederror"},
            "gradient_booster": {"name": "gbtree", "model": {"trees": [tree]}},
        }
    }
    metadata = {
        "feature_columns": ["forecast_shortwave_radiation"],
        "observed_peak_w": 5000,
        "feature_schema_version": schema,
        "safe_prediction_factor": 0.8,
    }
    (path / "model.json").write_text(json.dumps(model))
    (path / "features.json").write_text(json.dumps(metadata))
    return PvForecastConfig(
        model_dir=path,
        **SITE,
        forecast_days=2,
        safe_forecast_factor=None,
        secondary_forecast_model="icon_eu",
    )


def series(steps, start=START, power=500):
    return {
        start + i * timedelta(minutes=15): {
            "shortwave_radiation": power,
            "global_tilted_irradiance": power,
        }
        for i in steps
    }


def test_model_cache_and_float32(tmp_path):
    write_model(tmp_path)
    old = validate_model(tmp_path)
    loaded = get_model(str(tmp_path))
    assert get_model(str(tmp_path)) is loaded
    assert loaded.predict([[0.09999999999], [0.09], [math.nan]]) == [1200, 100, 100]
    write_model(tmp_path, power=888)
    assert model_fingerprint(tmp_path) != old
    assert get_model(str(tmp_path)).predict([[42]]) == [888]
    # Only metadata changes. The path is identical.
    meta = tmp_path / "features.json"
    d = json.loads(meta.read_text())
    d.update({"safe_prediction_factor": 0.5})
    meta.write_text(json.dumps(d))
    assert get_model(str(tmp_path)).safe_prediction_factor == 0.5


@pytest.mark.parametrize(
    "bad_data",
    [
        {"observed_peak_w": float("nan")},
        {"observed_peak_w": 0},
        {"observed_peak_w": True},
        {"safe_prediction_factor": False},
        {"safe_prediction_factor": 1.1},
        {"feature_columns": ["not_a_feature"]},
        {"feature_columns": ["timestamp"]},
        {"feature_columns": ["hour", "minute"]},
        {"feature_schema_version": 5},
    ],
)
def test_bad_metadata(tmp_path, bad_data):
    write_model(tmp_path)
    path = tmp_path / "features.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **bad_data}))
    with pytest.raises(ValueError):
        validate_model(tmp_path)


def test_cyclic_tree_is_rejected(tmp_path):
    write_model(tmp_path)
    path = tmp_path / "model.json"
    d = json.loads(path.read_text())
    d["learner"]["gradient_booster"]["model"]["trees"][0]["left_children"][0] = 0
    path.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="branch"):
        validate_model(tmp_path)


def test_partial_hour_and_missing_weather(tmp_path):
    cfg = write_model(tmp_path)
    with patch.object(
        forecast,
        "fetch_open_meteo_forecast",
        side_effect=[series(range(8)), series([0, 1, 3, 4])],
    ) as fetch:
        result = create_pv_forecast(cfg, now=START + timedelta(minutes=5))
    assert all(c.kwargs["panel"] is None for c in fetch.call_args_list)
    assert result.current_slot == START
    assert len(result.forecast_points) == 2
    assert result.current_power_w == 1200
    assert result.safe_current_power_w == 960
    assert result.total_energy_kwh == pytest.approx(0.5)
    assert result.safe_total_energy_kwh == pytest.approx(0.4)
    with (
        patch.object(
            forecast, "fetch_open_meteo_forecast", return_value=series([1, 2])
        ),
        pytest.raises(ValueError, match="current"),
    ):
        create_pv_forecast(cfg, now=START)


def test_night_and_panel_orientation(tmp_path):
    cfg = write_model(tmp_path, schema=2)
    night = START.replace(hour=0)
    with patch.object(
        forecast, "fetch_open_meteo_forecast", return_value=series(range(8), night)
    ) as fetch:
        result = create_pv_forecast(cfg, now=night)
    assert (
        result.current_power_w
        == result.total_energy_kwh
        == result.safe_total_energy_kwh
        == 0
    )
    assert all(
        c.kwargs["panel"] == {"azimuth": 170.0, "tilt": 45}
        for c in fetch.call_args_list
    )
    assert weather.panel_parameters(90, 35) == {"azimuth": -90, "tilt": 35}


def test_hour_boundaries_and_partial_data():
    block = {
        "time": [START.timestamp() + 900 * i for i in range(4)],
        "shortwave_radiation": [0, 100, 200, None],
        "global_tilted_irradiance": [0, 125, 240, None],
    }
    data = weather.parse_minutely_15_forecast(
        {"minutely_15": block}, interval_start=True
    )
    assert len(data) == 2
    assert data[START]["shortwave_radiation"] == 100
    assert "visibility" not in data[START]
    rows = build_feature_rows(
        data, data, observed_peak_w=5000, **SITE, missing=math.nan
    )
    assert rows[0]["hour"] == 12
    assert rows[0]["_timestamp"] == START
    assert math.isnan(rows[0]["icon_visibility"])
    assert (
        weather.parse_minutely_15_forecast({"minutely_15": {"time": block["time"]}})
        == {}
    )


def test_both_autumn_hours_and_utc_offsets():
    block = {
        "time": ["2026-10-25T02:00:00+02:00", "2026-10-25T02:00:00+01:00"],
        "shortwave_radiation": [0, 0],
        "global_tilted_irradiance": [0, 0],
    }
    data = weather.parse_minutely_15_forecast({"minutely_15": block})
    rows = build_feature_rows(data, data, observed_peak_w=5000, **SITE)
    assert [r["hour"] for r in rows] == [2, 2]
    assert rows[1]["_timestamp"] - rows[0]["_timestamp"] == timedelta(hours=1)
    block["time"] = ["2026-10-25T02:00"]
    with pytest.raises(ValueError, match="offsets"):
        weather.parse_minutely_15_forecast(
            {"minutely_15": block}, timezone="Europe/Vienna"
        )


def test_weather_request_budget_and_redaction():
    with patch.object(weather, "urlopen") as opener:
        with pytest.raises(OSError):
            weather.fetch_json("https://example.invalid", {}, deadline=0)
        opener.assert_not_called()
        opener.side_effect = HTTPError("private", 400, "site secret", {}, None)
        with pytest.raises(OSError, match="HTTP 400") as err:
            weather.fetch_json("https://example.invalid", {"latitude": 48})
        assert "private" not in str(err.value)
        assert "secret" not in str(err.value)
        assert opener.call_count == 1


def test_bundled_model_is_runnable_and_bounded():
    path = COMPONENT / "models" / "default"
    assert validate_model(path) == model_fingerprint(path)
    model = get_model(str(path))
    data = series(range(5))
    rows = build_feature_rows(data, data, observed_peak_w=model.observed_peak_w, **SITE)
    matrix = build_feature_matrix(rows, model.feature_columns)
    assert len(matrix[0]) == 324
    assert all(0 <= v < 20000 for v in model.predict(matrix))


def test_optional_xgboost_reference():
    pytest.importorskip("xgboost")
    path = str(COMPONENT / "models" / "default")
    model = get_model(path)
    data = series(range(21))
    rows = build_feature_rows(data, data, observed_peak_w=model.observed_peak_w, **SITE)
    matrix = build_feature_matrix(rows, model.feature_columns)
    assert model.predict(matrix) == pytest.approx(
        get_model(path, "xgboost").predict(matrix), abs=0.01
    )


def test_mixed_model_files_are_rejected(tmp_path):
    write_model(tmp_path)
    path = tmp_path / "features.json"
    d = json.loads(path.read_text())
    d["model_sha256"] = model_checksum(tmp_path / "model.json")
    path.write_text(json.dumps(d))
    assert validate_model(tmp_path)
    write_model(tmp_path, power=1234)
    path.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="same export"):
        validate_model(tmp_path)


@pytest.mark.parametrize(
    ("day", "count"),
    [("2026-03-29T00:00:00+01:00", 92), ("2026-10-25T00:00:00+02:00", 100)],
)
def test_complete_site_day_on_dst_change(day, count):
    now = datetime.fromisoformat(day)
    start = now.astimezone(UTC)
    stamps = [
        (start + timedelta(minutes=15 * i)).timestamp() for i in range(-4, count + 4)
    ]
    raw = {
        "minutely_15": {
            "time": stamps,
            "shortwave_radiation": [0] * len(stamps),
            "global_tilted_irradiance": [0] * len(stamps),
        }
    }
    with patch.object(weather, "fetch_json", return_value=raw) as request:
        rows = weather.fetch_open_meteo_forecast(
            48.2, 16.3, "Europe/Vienna", 1, now=now, panel={"tilt": 35, "azimuth": 0}
        )
    params = request.call_args.args[1]
    assert params["start_date"] == start.date().isoformat()
    assert params["timezone"] == "GMT"
    assert len(rows) == count
    assert min(rows) == start
    assert max(rows) == start + timedelta(minutes=15 * (count - 1))
