# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""PV readings on a temporary Home Assistant Recorder, with no external devices."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.components.recorder import get_instance, statistics
from homeassistant.components.recorder.db_schema import StatisticsShortTerm
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.helpers.recorder import async_initialize_recorder
from homeassistant.util import dt as dt_util
from sqlalchemy.exc import SQLAlchemyError

from custom_components.pv_forecast_planner.recorder import (
    async_read_battery,
    async_read_power,
    async_read_recent,
)

ENTITY = "sensor.roof_power"
HOUR = timedelta(hours=1)
STEP = timedelta(minutes=5)


def _meta(entity=ENTITY, unit="kW", unit_class="power"):
    return {
        "statistic_id": entity,
        "unit_class": unit_class,
        "unit_of_measurement": unit,
        "mean_type": StatisticMeanType.ARITHMETIC,
        "has_sum": False,
        "name": None,
        "source": "recorder",
    }


def test_recorder(tmp_path):
    asyncio.run(_exercise(tmp_path))


async def _exercise(path):
    hass = core.HomeAssistant(str(path))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    first = datetime(2025, 10, 26, 0, tzinfo=UTC)
    zone = ZoneInfo("Europe/Vienna")
    try:
        assert await bootstrap.async_load_base_functionality(hass)
        assert not await async_read_power(hass, ENTITY, first, first + HOUR)
        async_initialize_recorder(hass)
        for domain in ("persistent_notification", "homeassistant", "recorder"):
            assert await setup.async_setup_component(hass, domain, {})
        await hass.async_start()
        instance = get_instance(hass)
        assert not await async_read_power(hass, ENTITY, first, first + HOUR)
        # Current display units may differ from the stored ones.
        hass.states.async_set(ENTITY, "2500", {"unit_of_measurement": "W"})
        statistics.async_import_statistics(
            hass,
            _meta(),
            [
                {"start": first + i * HOUR, "mean": value}
                for i, value in ((0, 0), (1, 2.5), (3, -1), (4, 1))
            ],
        )
        other = "sensor.carport_power"
        hass.states.async_set(other, "1.5", {"unit_of_measurement": "kW"})
        statistics.async_import_statistics(
            hass, _meta(other, "W"), [{"start": first, "mean": 1500}]
        )
        invalid = "sensor.energy"
        statistics.async_import_statistics(
            hass, _meta(invalid, "kWh", "energy"), [{"start": first, "mean": 100}]
        )
        instance.async_import_statistics(
            _meta(),
            [
                {"start": first + STEP, "mean": 2.25},
                {"start": first + 3 * STEP, "mean": 1.5},
            ],
            StatisticsShortTerm,
        )
        battery = "sensor.battery_soc_forecast"
        hass.states.async_set(battery, "42", {"unit_of_measurement": "%"})
        instance.async_import_statistics(
            _meta(battery, "%", None),
            [
                {"start": first + i * STEP, "mean": value}
                for i, value in enumerate((0, 100, 34.5, 101, -5))
            ],
            StatisticsShortTerm,
        )
        await instance.async_block_till_done()

        assert await async_read_battery(hass, battery, first, first + HOUR) == {
            first: 0.0,
            first + STEP: 100.0,
            first + 2 * STEP: 34.5,
        }
        assert not await async_read_battery(hass, ENTITY, first, first + HOUR)
        assert not await async_read_recent(hass, battery, first, first + HOUR)

        # Both hours beginning at 02:00 exist, in different UTC offsets.
        assert await async_read_power(
            hass, ENTITY, first.astimezone(zone), (first + 4 * HOUR).astimezone(zone)
        ) == {first: 0.0, first + HOUR: 2500.0}
        assert await async_read_power(
            hass, ENTITY, first.astimezone(zone), (first + HOUR).astimezone(zone)
        ) == {first: 0.0}
        assert await async_read_power(hass, other, first, first + HOUR) == {first: 1500}
        assert not await async_read_power(hass, invalid, first, first + HOUR)
        assert not await async_read_power(
            hass, ENTITY, first + STEP, first + 2 * HOUR - STEP
        )
        assert await async_read_recent(hass, ENTITY, first, first + 4 * STEP) == {
            first + STEP: 2250,
            first + 3 * STEP: 1500,
        }
        assert not await async_read_recent(hass, ENTITY, first, first + STEP)
        assert not await async_read_power(hass, ENTITY, first, first)
        assert not await async_read_power(
            hass, ENTITY, first.replace(tzinfo=None), first + HOUR
        )
        with patch.object(statistics, "get_metadata", side_effect=SQLAlchemyError):
            assert not await async_read_power(hass, ENTITY, first, first + HOUR)

        now = dt_util.utcnow()
        hass.states.async_set(ENTITY, "unavailable", {"unit_of_measurement": "W"})
        assert not await async_read_recent(hass, ENTITY, now - HOUR, now)
        # Valid history remains available even when an inverter is offline.
        assert await async_read_power(hass, ENTITY, first, first + HOUR) == {first: 0}
        hass.states.async_set(ENTITY, "1300", {"unit_of_measurement": "W"})
        last = now.replace(second=0, microsecond=0, minute=now.minute // 5 * 5) - STEP
        ts = last.timestamp()
        rows = [
            {"start": ts, "end": ts + 300, "mean": 1234},
            {"start": ts - 300, "end": ts, "mean": float("nan")},
            {"start": ts - 600, "end": ts - 300, "mean": None},
            {"start": ts + 300, "end": ts + 600, "mean": 1400},
        ]
        with patch.object(
            statistics, "statistics_during_period", return_value={ENTITY: rows}
        ):
            assert await async_read_recent(hass, ENTITY, now - HOUR, now) == {
                last: 1234
            }
            with patch.object(dt_util, "utcnow", return_value=now + HOUR):
                assert not await async_read_recent(hass, ENTITY, now, now + HOUR)
    finally:
        await hass.async_stop(force=True)
