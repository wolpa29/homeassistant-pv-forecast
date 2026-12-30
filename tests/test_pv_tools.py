# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Training and import parity, exercised offline without portal credentials."""

import csv
import json
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import pv_measurements
from ml import build_dataset as dataset
from ml import train_model
from pv.forecast import validate_model
from pv_measurements import parse_number, power_column, read_sunnyportal_measurements
from scrapers import weather


def test_observed_peak_uses_training_rows_only():
    values = [4200.0] * 7 + [9000.0] * 3
    assert dataset.training_peak(values, None) == 4200.0
    assert dataset.training_peak(values, 8000.0) == 8000.0
    with pytest.raises(ValueError):
        dataset.training_peak([0] * 12, None)


def test_decimal_separator_and_units():
    assert parse_number("123,4") == 123.4
    assert parse_number("1.234,50") == 1234.5
    assert parse_number("1,234.50") == 1234.5
    assert parse_number("1,234", "en") == 1234
    assert parse_number("1,234", "de") == 1.234
    assert parse_number("inf") is None
    assert power_column(["Time", "PV power generation [kW]"]) == (1, 1000)
    with pytest.raises(ValueError):
        power_column(["Zeit", "PV-Erzeugung in kWh"])
    with pytest.raises(ValueError):
        power_column(["Time", "PV power generation [MW]"])


def test_training_dst_days(monkeypatch):
    monkeypatch.setattr(dataset, "ZONE", ZoneInfo("Europe/Vienna"))
    for date, expected in (("2026-03-29", 92), ("2026-10-25", 100)):
        day = datetime.fromisoformat(date)
        slots = list(dataset.iter_expected_timestamps(day, day))
        assert len(set(slots)) == expected


def test_no_lookahead_over_gaps(monkeypatch):
    monkeypatch.setattr(train_model, "NEIGHBOR_OFFSETS", (-3, 3))
    rows = [
        {
            "timestamp": (
                datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=15 * i)
            ).isoformat(),
            "solar_elevation_deg": 12,
            train_model.TARGET_COLUMN: 10,
            "hour": i,
        }
        for i in [0, 1, 2, 3, 7, 8, 9, 10, 11, 12]
    ]
    data = train_model.build_feature_matrix(rows, ["hour"], ["hour"])
    assert data["features"][0][2] == 3
    assert data["features"][3][2] == 3
    assert data["features"][4][1] == 7
    assert data["features"][6][2] == 9


def test_schema_v2_training_and_metadata(tmp_path, monkeypatch):
    start = datetime(2026, 6, 1, tzinfo=UTC)
    monkeypatch.setattr(dataset, "ZONE", ZoneInfo("UTC"))
    monkeypatch.setattr(dataset, "LATITUDE", 48.2)
    monkeypatch.setattr(dataset, "LONGITUDE", 16.3)
    monkeypatch.setattr(dataset, "TIMEZONE", "UTC")
    monkeypatch.setattr(dataset, "PV_OBSERVED_PEAK_W", None)
    for module in (weather, dataset):
        monkeypatch.setattr(module, "PV_PANEL_TILT_DEG", 25.0)
        monkeypatch.setattr(module, "PV_PANEL_AZIMUTH_DEG", 180.0)
    times = [start + timedelta(minutes=15 * i) for i in range(97)]
    raw = {
        "minutely_15": {
            "time": [t.timestamp() for t in times],
            "shortwave_radiation": list(range(97)),
            "global_tilted_irradiance": [2 * i for i in range(97)],
        }
    }
    with patch.object(weather, "fetch_json", return_value=raw) as fetch:
        weather.fetch_historical_forecast(
            start, start, 48.2, 16.3, "UTC", tmp_path / "weather.csv"
        )
    args = fetch.call_args.args[1]
    assert args["azimuth"] == 0 and args["tilt"] == 25
    assert args["timeformat"] == "unixtime"
    with (tmp_path / "pv.csv").open("w") as file:
        writer = csv.writer(file)
        writer.writerow(["timestamp", "pv_power_w"])
        for i, t in enumerate(times):
            writer.writerow([t.isoformat(), 1234 if i < 67 else 9000])
    count = dataset.build_dataset(
        tmp_path / "pv.csv",
        tmp_path / "weather.csv",
        tmp_path / "weather.csv",
        tmp_path / "out.csv",
        start,
        start,
    )
    assert count == 96
    with (tmp_path / "out.csv").open() as file:
        rows = list(csv.DictReader(file))
    assert {row["feature_schema_version"] for row in rows} == {"2"}
    assert {float(row["pv_observed_peak_w"]) for row in rows} == {1234.0}
    assert math.isnan(float(rows[0]["icon_visibility"]))
    assert float(rows[0]["forecast_shortwave_radiation"]) == 1


def test_optional_portable_export(tmp_path, monkeypatch):
    xgb = pytest.importorskip("xgboost")
    pytest.importorskip("sklearn")
    monkeypatch.setattr(train_model, "MODEL_DIR", tmp_path)
    sample = [[i] for i in range(24)]
    model = xgb.XGBRegressor(n_estimators=5, max_depth=2, n_jobs=1)
    model.fit(sample, [i * 100 for i in range(24)])
    train_model.save_model_artifacts(model, ["hour"], {}, 5000.0, 2, sample)
    assert validate_model(tmp_path)
    assert (
        json.loads((tmp_path / "features.json").read_text())["feature_schema_version"]
        == 2
    )


def test_portal_intervals_and_units(tmp_path, monkeypatch):
    monkeypatch.setattr(pv_measurements, "SUNNYPORTAL_TIMESTAMP", "auto")
    monkeypatch.setattr(pv_measurements, "SUNNYPORTAL_NUMBER_FORMAT", "auto")
    (tmp_path / "Energy_Balance_2026_05_01.csv").write_text(
        "Zeit;PV-Leistung [kW];Netzbezug [W]\n"
        "00:15;0,2;567\n"
        "12:15;1,234;123\n"
        "24:00;0;450\n"
    )
    rows, _, duplicates, empty = read_sunnyportal_measurements(tmp_path)
    assert not duplicates and not empty
    assert rows[datetime(2026, 5, 1)]["pv_power_w"] == 200
    assert rows[datetime(2026, 5, 1, 12)]["pv_power_w"] == 1234
    assert rows[datetime(2026, 5, 1, 23, 45)]["pv_power_w"] == 0


def test_reject_unquoted_decimal_comma(tmp_path):
    path = tmp_path / "pv.csv"
    path.write_text("timestamp,pv_power_w\n2026-05-01T10:00:00+02:00,123,4\n")
    with pytest.raises(ValueError, match="Quote decimal commas"):
        dataset.read_pv_measurements(path)


def test_night_and_transition_match_production():
    from pv.physical_model import is_night_interval

    class Model:
        def predict(self, features):
            return [500, 350, -10, 400]

    split = {
        "features": [[0]] * 4,
        "night": [is_night_interval(value) for value in [-5, -4, 0, 45]],
    }
    actual = train_model.predict_split(Model(), split)
    assert actual == [0, 350, 0, 400]
    errors = train_model.metric_values([0, 250, 0, 500], actual)
    assert errors["mae_w"] == 50
    assert errors["over_energy_kwh"] == errors["under_energy_kwh"] == 0.025
