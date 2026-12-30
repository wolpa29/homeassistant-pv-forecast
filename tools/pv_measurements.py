# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""Build the generic PV measurements CSV from SunnyPortal raw files."""

from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import (
    PV_MEASUREMENTS_CSV,
    SUNNYPORTAL_NUMBER_FORMAT,
    SUNNYPORTAL_RAW_DIR,
    SUNNYPORTAL_TIMESTAMP,
)

FILENAME_RE = re.compile(r"Energy_Balance_(\d{4})_(\d{2})_(\d{2})\.csv$")


def parse_date_from_filename(path: Path):
    match = FILENAME_RE.match(path.name)
    if not match:
        raise ValueError(f"Filename does not match SunnyPortal format: {path.name}")
    year, month, day = map(int, match.groups())
    return datetime(year, month, day).date()


def parse_time_cell(value: str):
    value = value.strip()
    value = value.removeprefix("=")
    value = value.strip('"')
    return time.min if value == "24:00" else datetime.strptime(value, "%H:%M").time()


def parse_number(value: str, number_format: str = "auto") -> float | None:
    """Parse decimal commas without silently multiplying power by ten."""
    raw = (
        value.strip()
        .removeprefix("\ufeff")
        .strip('"')
        .replace("\u00a0", "")
        .replace(" ", "")
    )
    if not raw:
        return None
    if number_format == "auto":
        number_format = "de" if raw.rfind(",") > raw.rfind(".") else "en"
    if number_format not in {"de", "en"}:
        raise ValueError("SUNNYPORTAL_NUMBER_FORMAT must be auto, de or en")
    thousands, decimal = (".", ",") if number_format == "de" else (",", ".")
    if thousands in raw and not re.fullmatch(
        rf"[+-]?\d{{1,3}}(?:{re.escape(thousands)}\d{{3}})+(?:{re.escape(decimal)}\d+)?",
        raw,
    ):
        raise ValueError("Unexpected thousands separator. Check the CSV locale.")
    try:
        number = float(raw.replace(thousands, "").replace(decimal, "."))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def power_column(header: list[str]) -> tuple[int, float]:
    """Locate instantaneous/mean PV power and never use an energy column."""
    for index, name in enumerate(header):
        normalized = name.casefold()
        if any(
            s in normalized
            for s in (
                "pv power generation",
                "pv-erzeugung",
                "pv-leistung",
                "pv-stromerzeugung",
            )
        ):
            unit_text = normalized.replace(" ", "")
            if "wh" in unit_text:
                raise ValueError(f"Energy instead of power in {name}")
            if re.search(r"\b[mg]w\b|\b[km]?w\s*/", normalized):
                raise ValueError(f"Expected W or kW in {name}")
            return index, 1000.0 if "kw" in unit_text else 1.0
    raise ValueError("PV power header not recognized, verify unit and column name")


def collect_sunnyportal_files(input_dir: Path, recursive: bool = False):
    pattern = "**/Energy_Balance_*.csv" if recursive else "Energy_Balance_*.csv"
    return sorted(
        (path for path in input_dir.glob(pattern) if FILENAME_RE.match(path.name)),
        key=parse_date_from_filename,
    )


def read_sunnyportal_measurements(input_dir: Path, recursive: bool = False):
    rows_by_timestamp = {}
    duplicates = []
    empty_values = []
    files = collect_sunnyportal_files(input_dir, recursive)
    if not files:
        raise SystemExit(f"No Energy_Balance_YYYY_MM_DD.csv files found in {input_dir}")

    for path in files:
        day = parse_date_from_filename(path)
        with path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.reader(file, delimiter=";")
            header = next(reader, None)
            if not header:
                print(f"WARNING: Empty SunnyPortal file: {path.name}")
                continue

            power_index, multiplier = power_column(header)
            rows = [r for r in reader if r and r[0].strip()]
            if SUNNYPORTAL_TIMESTAMP not in ("auto", "start", "end"):
                raise ValueError("SUNNYPORTAL_TIMESTAMP must be auto, start or end")
            at_end = SUNNYPORTAL_TIMESTAMP == "end" or (
                SUNNYPORTAL_TIMESTAMP == "auto"
                and rows
                and parse_time_cell(rows[0][0]) == time(0, 15)
                and parse_time_cell(rows[-1][0]) == time.min
            )
            for row_number, row in enumerate(rows, start=1):
                if len(row) <= power_index:
                    continue

                slot_time = parse_time_cell(row[0])
                timestamp_day = day
                if row_number > 1 and slot_time == time(0, 0):
                    timestamp_day = day + timedelta(days=1)
                timestamp = datetime.combine(timestamp_day, slot_time)
                if at_end:
                    timestamp -= timedelta(minutes=15)
                pv_power_w = parse_number(row[power_index], SUNNYPORTAL_NUMBER_FORMAT)
                if pv_power_w is None:
                    empty_values.append((timestamp, path.name))
                    continue

                if timestamp in rows_by_timestamp:
                    duplicates.append(timestamp)
                    continue

                rows_by_timestamp[timestamp] = {
                    "timestamp": timestamp,
                    "pv_power_w": pv_power_w * multiplier,
                    "source": path.name,
                }

    return rows_by_timestamp, files, duplicates, empty_values


def write_measurements(rows_by_timestamp, output_path: Path):
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=["timestamp", "pv_power_w", "source"],
        )
        writer.writeheader()
        for timestamp in sorted(rows_by_timestamp):
            row = rows_by_timestamp[timestamp]
            writer.writerow(
                {
                    "timestamp": timestamp.isoformat(sep=" "),
                    "pv_power_w": round(float(row["pv_power_w"]), 3),
                    "source": row["source"],
                }
            )


def main():
    parser = argparse.ArgumentParser(
        description="Converts SunnyPortal raw Energy Balance CSVs to generic PV measurements."
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=SUNNYPORTAL_RAW_DIR,
        help="Directory with SunnyPortal Energy_Balance_YYYY_MM_DD.csv files.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=PV_MEASUREMENTS_CSV,
        help="Generic output CSV with timestamp,pv_power_w,source.",
    )
    parser.add_argument(
        "--recursive", action="store_true", help="Search input directory recursively."
    )
    args = parser.parse_args()

    rows_by_timestamp, files, duplicates, empty_values = read_sunnyportal_measurements(
        args.input_dir,
        args.recursive,
    )
    write_measurements(rows_by_timestamp, args.output)

    print("PV measurements CSV created")
    print(f"SunnyPortal files: {len(files)}")
    print(f"Rows: {len(rows_by_timestamp)}")
    print(f"Duplicate timestamps skipped: {len(duplicates)}")
    print(f"Empty PV values skipped: {len(empty_values)}")
    print(f"Output: {args.output}")


if __name__ == "__main__":
    main()
