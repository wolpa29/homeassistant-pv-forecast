# Copyright © 2026 Paul Wolfmajer
# SPDX-License-Identifier: GPL-3.0-only

"""HA chart archives are issued snapshots. Missing readings remain gaps."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import probatio as vol
import pytest
from homeassistant.auth.permissions.const import POLICY_READ

from custom_components.pv_forecast_planner import history, overlay
from custom_components.pv_forecast_planner.const import DOMAIN
from custom_components.pv_forecast_planner.timeline import STEP

NOW = datetime(2026, 10, 25, 1, 15, tzinfo=UTC)
METERS = {"primary": "sensor.roof", "a2": "sensor.carport"}


def test_persist_reload_and_gap():
    async def run():
        store = AsyncMock()
        past = NOW - STEP
        views = {
            k: SimpleNamespace(view=SimpleNamespace(current_slot=past, power=100))
            for k in METERS
        }
        with patch.object(overlay, "trace_store", return_value=store):
            trace = overlay.Trace(None, None, METERS)
            await trace.async_capture(views, past)
            await trace.async_capture(views, past + timedelta(minutes=1))
            store.async_save.assert_awaited_once()
            views["primary"].view.power = 150
            await trace.async_capture(views, past, refresh=True)
            store.async_load.return_value = store.async_save.await_args.args[0]
            trace = overlay.Trace(None, None, METERS)
            await trace.async_load(NOW)
            changed = overlay.Trace(None, None, METERS | {"a2": "sensor.new"})
            await changed.async_load(NOW)
            assert not changed.points["a2"] and changed.points["primary"]

        async def sample(hass, meter, start, end):
            assert end == NOW and end - start == timedelta(days=1)
            rows = {past + i * STEP / 3: 50 + i * 10 for i in range(-3, 3)}
            if meter == "sensor.carport":
                del rows[past - STEP]
            return rows

        with (
            patch.object(overlay.dt_util, "utcnow", return_value=NOW),
            patch.object(overlay, "async_read_intervals", side_effect=sample) as read,
        ):
            whole = (await trace.async_overlay("total"))["points"]
            assert len(whole) == 96 and whole[-1] == [past.isoformat(), 120, 250]
            assert whole[-2][1:] == [None, None]
            single = (await trace.async_overlay("primary"))["points"]
            assert single[-1][1:] == [60, 150] and single[-2][1] == 30
            assert read.await_count == 2

    asyncio.run(run())


def test_overlay_authorization():
    async def run():
        site = SimpleNamespace(production=METERS, trace=AsyncMock())
        entry = SimpleNamespace(entry_id="abc", runtime_data=site)
        hass = SimpleNamespace(
            data={},
            config_entries=MagicMock(),
            async_create_background_task=MagicMock(),
            states=MagicMock(),
        )
        hass.config_entries.async_loaded_entries.return_value = [entry]
        history.async_register_history(hass)
        command, schema = hass.data["websocket_api"][f"{DOMAIN}/overlay"]
        msg = schema({"type": f"{DOMAIN}/overlay", "id": 9, "entity_id": "sensor.pv"})
        for invalid in (0, 169, True, 1.5, "12", None):
            with pytest.raises(vol.Invalid):
                schema({**msg, "past_hours": invalid})
        entity = SimpleNamespace(
            unique_id="abc_forecast_power",
            platform=DOMAIN,
            config_entry_id="abc",
            config_subentry_id=None,
            disabled_by=None,
        )

        async def request(denied, **config):
            conn = MagicMock()
            conn.user.permissions.check_entity.side_effect = lambda name, policy: (
                policy == POLICY_READ and name != denied
            )
            with patch.object(history.er, "async_get") as registry:
                registry.return_value.async_get.return_value = entity
                command(hass, conn, schema({**msg, **config}))
                await hass.async_create_background_task.call_args.args[0]
            return conn

        for meter in ("sensor.pv", *METERS.values()):
            (await request(meter)).send_error.assert_called_once()
        site.trace.async_overlay.assert_not_awaited()
        (await request(None)).send_result.assert_called_once()
        site.trace.async_overlay.assert_awaited_once_with(
            "total", past_hours=24, battery_entity=None, grid_entity=None
        )

        # A previous user's cached history must not bypass read permissions.
        with patch.object(overlay, "trace_store"):
            site.trace = overlay.Trace(hass, None, METERS)
        battery = "sensor.soc"
        hass.states.get.return_value = SimpleNamespace(
            attributes={"unit_of_measurement": "%"}
        )

        async def rows(entity, denied=None):
            conn = await request(denied, past_hours=1, battery_entity=entity)
            conn.send_error.assert_not_called()
            return conn.send_result.call_args.args[1]["points"]

        past = NOW - STEP
        samples = {past + i * STEP / 3: 50 + i for i in range(-3, 3) if i != -2}
        with (
            patch.object(overlay.dt_util, "utcnow", return_value=NOW),
            patch.object(overlay, "async_read_intervals", return_value=samples),
            patch.object(overlay, "async_read_battery", return_value=samples) as soc,
        ):
            allowed = await rows(battery)
            assert len(allowed) == 4 and allowed[-1][1:] == [102, None, 51]
            assert allowed[-2][1:] == [None, None, None]
            hass.states.get.reset_mock()
            for name in (battery, "light.soc", "not-an-entity"):
                hidden = await rows(name, denied=battery)
                assert hidden[-1][1:] == [102, None, None]
            hass.states.get.assert_not_called()
            hass.states.get.return_value.attributes["unit_of_measurement"] = "W"
            assert (await rows(battery))[-1][1:] == [102, None, None]
            soc.assert_awaited_once_with(hass, battery, NOW - timedelta(hours=1), NOW)

        grid = "sensor.grid_import"
        sensors = {
            battery: SimpleNamespace(attributes={"unit_of_measurement": "%"}),
            grid: SimpleNamespace(attributes={"unit_of_measurement": "kW"}),
        }
        hass.states.get.side_effect = sensors.get
        # The Recorder API converts kW to W before the quarter-hour average.
        imports = {
            past + i * STEP / 3: value
            for i, value in enumerate((0, 0, 0, 840, -20, 600, 800, 900, 1100), -6)
        }
        with (
            patch.object(overlay.dt_util, "utcnow", return_value=NOW),
            patch.object(overlay, "async_read_intervals", return_value=imports) as read,
        ):

            async def grid_rows(name=grid, denied=None, **options):
                conn = await request(denied, past_hours=1, grid_entity=name, **options)
                conn.send_error.assert_not_called()
                return conn.send_result.call_args.args[1]["points"]

            allowed = await grid_rows()
            assert [row[4] for row in allowed] == [None, 0, None, 933.3]
            assert allowed[-1][1:] == [102, None, None, 933.3]
            sensors[grid].attributes["unit_of_measurement"] = "W"
            combined = await grid_rows(battery_entity=battery)
            assert combined[-1][1:] == [102, None, 51, 933.3]
            hass.states.get.reset_mock()
            for name in (grid, "light.grid", "sensor.invalid!"):
                hidden = await grid_rows(name, denied=grid)
                assert hidden[-1][1:] == [102, None, None, None]
            hass.states.get.assert_not_called()
            hidden = await grid_rows(denied=grid, battery_entity=battery)
            assert hidden[-1][1:] == [102, None, 51, None]
            sensors[grid].attributes["unit_of_measurement"] = "kWh"
            for name in (grid, battery, "sensor.missing"):
                assert (await grid_rows(name))[-1][1:] == [102, None, None, None]
            read.assert_awaited_once_with(hass, grid, NOW - timedelta(hours=1), NOW)

    asyncio.run(run())


def test_week_window_reload_resize_and_cache():
    async def run():
        week = NOW - timedelta(days=7)
        store = AsyncMock()
        store.async_load.return_value = {
            "primary": {
                "meter": "sensor.roof",
                "values": [
                    [int((week + i * STEP).timestamp()), i + 1] for i in range(-1, 673)
                ],
            }
        }
        with patch.object(overlay, "trace_store", return_value=store):
            trace = overlay.Trace(None, None, {"primary": "sensor.roof"})
            await trace.async_load(NOW + timedelta(minutes=14))
        assert len(trace.points["primary"]) == 673
        assert min(trace.points["primary"]) == week
        with (
            patch.object(overlay.dt_util, "utcnow", return_value=NOW),
            patch.object(overlay, "async_read_intervals", return_value={}) as read,
            patch.object(overlay, "async_read_battery", return_value={}) as soc,
        ):
            await trace.async_overlay("primary", 2)
            whole = (await trace.async_overlay("total", 168, "sensor.soc"))["points"]
            assert len(whole) == 672
            assert whole[0] == [week.isoformat(), None, 1, None]
            assert whole[-1] == [(NOW - STEP).isoformat(), None, 672, None]
            read.assert_awaited_with(None, "sensor.roof", week, NOW)
            subset = (await trace.async_overlay("primary", 6, "sensor.soc"))["points"]
            assert subset == whole[-24:]
            assert read.await_count == 2 and soc.await_count == 1
            for i in range(10):
                await trace.async_overlay("primary", 1, f"sensor.soc_{i}")
            assert len(trace.actual) <= 5

        record = SimpleNamespace(
            view=SimpleNamespace(current_slot=NOW + STEP, power=99)
        )
        await trace.async_capture({"primary": record}, NOW + STEP)
        saved = store.async_save.await_args.args[0]["primary"]["values"]
        assert len(saved) == 673 and saved[0][0] == (week + STEP).timestamp()
        assert saved[-1] == [(NOW + STEP).timestamp(), 99]

    asyncio.run(run())


def test_upgrade_preserves_observed_forecast_and_rewrites_columns():
    async def run():
        store = AsyncMock()
        stamp = int((NOW - STEP).timestamp())
        store.async_load.return_value = {
            "primary": {
                "meter": "sensor.roof",
                "values": [[stamp, 2300, 2070]],
            }
        }
        with patch.object(overlay, "trace_store", return_value=store):
            trace = overlay.Trace(None, None, {"primary": "sensor.roof"})
            await trace.async_load(NOW)
            assert trace.points["primary"] == {NOW - STEP: 2300}
            await trace.async_capture({}, NOW)
            assert store.async_save.await_args.args[0]["primary"]["values"] == [
                [stamp, 2300]
            ]
            await trace.async_capture({}, NOW + STEP)
            store.async_save.assert_awaited_once()

    asyncio.run(run())


def test_late_recorder_intervals_do_not_poison_the_tail_cache():
    async def run():
        with patch.object(overlay, "trace_store"):
            trace = overlay.Trace(None, None, METERS)
        last = NOW - STEP
        now = NOW + timedelta(seconds=1)

        async def sample(hass, meter, start, end):
            return {
                last + j * STEP / 3: 50 + 10 * j
                for j in range(3)
                if j < 2 or now > NOW + timedelta(seconds=10)
            }

        async def values():
            data = await trace.async_overlay(
                "total", battery_entity="sensor.soc", grid_entity="sensor.grid"
            )
            return data["points"][-1][1:]

        with (
            patch.object(overlay.dt_util, "utcnow", side_effect=lambda: now),
            patch.object(overlay, "async_read_intervals", side_effect=sample) as read,
            patch.object(overlay, "async_read_battery", side_effect=sample),
        ):
            assert await values() == [None, None, None, None]
            now = NOW + timedelta(seconds=20)
            assert await values() == [120, None, 60, 60]
            now = NOW + timedelta(seconds=90)
            assert await values() == [120, None, 60, 60]
            assert read.await_count == 6

    asyncio.run(run())
