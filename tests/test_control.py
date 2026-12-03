# Written by Claude, guided by Chris.
"""Storing a control mode and setpoint as the pump's own, over the mock backend."""

from __future__ import annotations

import pytest
from modbus_connection import ModbusTimeoutError
from modbus_connection.mock import MockModbusUnit

from grundfos_modbus import (
    ClearOutcome,
    ControlMode,
    ControlState,
    GrundfosPump,
    Setting,
    StoreOutcome,
    StoreTiming,
    local_modes,
)

from .sim import Magna3

NOW = StoreTiming(0, 0, 0, 0)
CP = Setting(ControlMode.CONSTANT_PRESSURE, 5808)
CF = Setting(ControlMode.CONSTANT_FLOW, 6381)


@pytest.fixture
def magna3(unit: MockModbusUnit) -> Magna3:
    """The live MAGNA3, local in constant flow 63.81 %."""
    return Magna3(unit)


async def test_store_constant_pressure(pump: GrundfosPump, magna3: Magna3) -> None:
    result = await pump.async_store_setting(CP, NOW)

    assert result.outcome is StoreOutcome.STORED
    assert result.outcome.ok
    assert magna3.local == (3, 5807)  # how a MAGNA3 reports a stored CP
    assert result.after.holds(CP)
    assert not result.after.remote
    assert magna3.writes[0] == (101, [4, 0, 5808])
    assert magna3.control_writes == [3, 19, 18, 0]
    assert result.copy_bits == (
        ("start", False),
        ("remote", False),
        ("copy requested", True),
        ("to local", True),
        ("local", True),
    )
    assert "stored: constant_pressure 58.08 %" in str(result)
    assert "copy bit after each step: start 0, remote 0" in str(result)


async def test_already_held_writes_nothing(pump: GrundfosPump, magna3: Magna3) -> None:
    result = await pump.async_store_setting(CF, NOW)
    assert result.outcome is StoreOutcome.ALREADY_HELD
    assert result.outcome.ok
    assert not result.outcome.wrote
    assert magna3.writes == []


async def test_a_setpoint_within_tolerance_is_held(
    pump: GrundfosPump, magna3: Magna3
) -> None:
    magna3.local = (3, 5806)
    magna3.power_cycle()
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.ALREADY_HELD


async def test_never_touches_a_pump_in_remote(
    pump: GrundfosPump, magna3: Magna3, unit: MockModbusUnit
) -> None:
    unit.holding[101], unit.holding[103] = 6, 5024
    unit.holding[100] = 3
    magna3.remote = True
    magna3._publish()
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.PUMP_IN_REMOTE
    assert not result.outcome.ok
    assert magna3.writes == []


async def test_never_touches_a_pump_in_remote_with_the_copy_bit(
    pump: GrundfosPump, magna3: Magna3, unit: MockModbusUnit
) -> None:
    unit.holding[101], unit.holding[103] = 7, 6381
    magna3.remote, magna3.copy_bit = True, True
    magna3._publish()
    result = await pump.async_store_setting(CF, NOW)
    assert result.outcome is StoreOutcome.PUMP_IN_REMOTE
    assert magna3.writes == []


async def test_refuses_with_the_watchdog_on(
    pump: GrundfosPump, magna3: Magna3, unit: MockModbusUnit
) -> None:
    unit.holding[11] = 30
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.WATCHDOG_ENABLED
    assert magna3.writes == []


async def test_a_stopped_pump_stays_stopped(pump: GrundfosPump, magna3: Magna3) -> None:
    magna3.on = magna3.local_on = False
    magna3._publish()
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.STORED
    assert magna3.control_writes == [1, 17, 16, 0]  # OnOffReq off throughout
    assert magna3.local == (3, 5807)
    assert not magna3.local_on
    assert not result.after.on


async def test_clearing_keeps_a_stopped_pump_stopped(
    pump: GrundfosPump, magna3: Magna3
) -> None:
    magna3.on = magna3.local_on = False
    magna3._publish()
    await pump.async_store_setting(CP, NOW)
    magna3.writes.clear()
    result = await pump.async_clear_copy_to_local(CP, NOW)
    assert result.outcome is ClearOutcome.CLEARED
    assert magna3.control_writes == [1, 0]
    assert not magna3.local_on


async def test_a_pump_that_changes_on_off_is_not_stored(
    pump: GrundfosPump, magna3: Magna3
) -> None:
    def start_it(*_: object) -> None:
        if not magna3.remote:  # someone presses start as it goes back to local
            magna3.on = magna3.local_on = True
            magna3._publish()

    magna3.on = magna3.local_on = False
    magna3._publish()
    magna3.unit.on_write(start_it)
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.NOT_STORED


async def test_a_latched_copy_bit_in_local_does_not_block(
    pump: GrundfosPump, magna3: Magna3
) -> None:
    magna3.copy_bit = True
    magna3._publish()
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.STORED
    assert result.copy_bits[0] == ("start", True)


async def test_remote_not_taken_hands_back(pump: GrundfosPump, magna3: Magna3) -> None:
    magna3.takes_remote = False
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.REMOTE_NOT_TAKEN
    assert result.outcome.wrote
    assert magna3.control_writes == [3, 0]
    assert magna3.local == (7, 6381)


async def test_copy_bit_not_set_hands_back(pump: GrundfosPump, magna3: Magna3) -> None:
    magna3.copy_sets = False
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.COPY_NOT_SET
    assert magna3.control_writes == [3, 19, 0]
    assert magna3.local == (7, 6381)
    assert not magna3.remote


async def test_a_copy_that_does_not_stick(pump: GrundfosPump, magna3: Magna3) -> None:
    magna3.copy_stores = False
    result = await pump.async_store_setting(CP, NOW)
    assert result.outcome is StoreOutcome.NOT_STORED
    assert magna3.control_writes == [3, 19, 18, 0]
    assert "now [remote 0, on 1, mode 7, setpoint 6381" in str(result)


async def test_power_lost_part_way_raises(
    pump: GrundfosPump, magna3: Magna3, unit: MockModbusUnit
) -> None:
    unit.fail_write(100, ModbusTimeoutError())
    with pytest.raises(ModbusTimeoutError):
        await pump.async_store_setting(CP, NOW)


async def test_clear_a_latched_copy_bit(pump: GrundfosPump, magna3: Magna3) -> None:
    await pump.async_store_setting(CP, NOW)
    magna3.power_cycle()
    magna3.writes.clear()

    result = await pump.async_clear_copy_to_local(CP, NOW)

    assert result.outcome is ClearOutcome.CLEARED
    assert result.before.copy_to_local
    assert not result.after.copy_to_local
    assert magna3.writes[0] == (101, [4, 0, 5808])
    assert magna3.control_writes == [3, 0]
    assert magna3.local == (3, 5807)


async def test_clear_with_no_bit_set_writes_nothing(
    pump: GrundfosPump, magna3: Magna3
) -> None:
    result = await pump.async_clear_copy_to_local(CF, NOW)
    assert result.outcome is ClearOutcome.NOT_SET
    assert magna3.writes == []


async def test_clear_skips_a_pump_on_another_setting(
    pump: GrundfosPump, magna3: Magna3
) -> None:
    magna3.copy_bit = True
    magna3._publish()
    result = await pump.async_clear_copy_to_local(CP, NOW)
    assert result.outcome is ClearOutcome.SKIPPED
    assert magna3.writes == []


async def test_clear_that_does_not_clear(pump: GrundfosPump, magna3: Magna3) -> None:
    await pump.async_store_setting(CP, NOW)
    magna3.clear_works = False
    result = await pump.async_clear_copy_to_local(CP, NOW)
    assert result.outcome is ClearOutcome.STILL_SET


async def test_clear_that_loses_the_setting(pump: GrundfosPump, magna3: Magna3) -> None:
    await pump.async_store_setting(CP, NOW)
    magna3.clear_works = False
    magna3.takes_remote = False

    def forget(*_: object) -> None:
        magna3.local = (7, 6381)
        magna3._publish()

    magna3.unit.on_write(forget)
    result = await pump.async_clear_copy_to_local(CP, NOW)
    assert result.outcome is ClearOutcome.SETTING_CHANGED


async def test_read_control_state(pump: GrundfosPump, magna3: Magna3) -> None:
    state = await pump.async_read_control_state()
    assert state == ControlState(
        remote=False,
        on=True,
        copy_to_local=False,
        control_mode=7,
        setpoint=6381,
        control_source=1,
        watchdog=0,
    )
    assert state.holds(CF)
    assert not state.holds(CP)
    assert not state.runs_remote(CF)
    assert str(state) == ("remote 0, on 1, mode 7, setpoint 6381, source 1, copy 0")


def test_setting() -> None:
    assert str(CP) == "constant_pressure 58.08 %"
    with pytest.raises(ValueError):
        Setting(ControlMode.CONSTANT_FLOW, 10001)
    with pytest.raises(ValueError):
        Setting(ControlMode.CONSTANT_FLOW, -1)


def test_local_modes() -> None:
    assert local_modes(ControlMode.CONSTANT_PRESSURE) == {3, 4, 5}
    assert local_modes(ControlMode.CONSTANT_FLOW) == {7}
    assert local_modes(ControlMode.PROPORTIONAL_PRESSURE) == {6}


def test_default_timing_matches_the_live_runs() -> None:
    assert StoreTiming() == StoreTiming(8.0, 6.0, 10.0, 8.0)
