# Written by Claude, guided by Chris.
"""Store a control mode and setpoint as the pump's own (local) setting.

The pump control block (registers 00101-00104) lets a Modbus master drive the
pump in *remote*. A remote setting is lost whenever the pump loses mains
power, and the pump comes back on its own *local* setting. To change the local
setting, the profile's CopyToLocal function copies the remote control context
(control mode, operating mode, on/off and setpoint) into the pump's EEPROM, on
a Remote -> Local transition with the copy request enabled.

``store_setting`` runs that sequence and verifies every step:

1. read the pump; do nothing if it already holds the setting, and refuse if
   the pump is in remote (someone else is driving it) or has the Modbus
   watchdog enabled;
2. write 00102-00104 = control mode, auto operation, setpoint, then
   00101 = remote + on/off, and check the pump took the setting in remote;
3. 00101 = remote + on/off + CopyToLocal, and check the CopyToLocal status
   bit (00201 bit 1) set;
4. 00101 = on/off + CopyToLocal (Remote -> Local: the copy happens here);
5. 00101 = 0, and check the pump reads back the setting in local.

On/off is copied along with the setting, so every step sends the pump's own
on/off as read in step 1: a running pump stays running and a stopped one
stays stopped.

On a MAGNA3 the CopyToLocal status bit can stay latched after a store. While
it stays set, a later Remote -> Local switch would store whatever the bus set,
so ``clear_copy_to_local`` clears it with one Remote -> Local round trip with
the copy request off and the same setting. Do that at a later power-up, not
straight after the store.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import IntFlag, StrEnum
from typing import TYPE_CHECKING

from .enums import ControlMode, PumpStatus

if TYPE_CHECKING:
    from .device import GrundfosPump

__all__ = [
    "LOCAL_READBACK",
    "SETPOINT_TOLERANCE",
    "ClearOutcome",
    "ClearResult",
    "ControlRequest",
    "ControlState",
    "Setting",
    "StoreOutcome",
    "StoreResult",
    "StoreTiming",
    "clear_copy_to_local",
    "local_modes",
    "read_control_state",
    "store_setting",
]

WATCHDOG = 11
"""00012, the CIM's Modbus watchdog timeout; 0 when disabled."""
CONTROL = 100
"""00101, the control request bits. See ``ControlRequest``."""
CONTROL_CONTEXT = 101
"""00102-00104: control mode, operation mode, setpoint."""

SETPOINT_TOLERANCE = 5
"""How far, in 0.01 %, a read-back setpoint may be from the one written.

A MAGNA3 stored 5808 reads back 5807 or 5806.
"""

LOCAL_READBACK: dict[ControlMode, frozenset[int]] = {
    ControlMode.CONSTANT_PRESSURE: frozenset(
        {
            ControlMode.CONSTANT_HEAD,
            ControlMode.CONSTANT_PRESSURE,
            ControlMode.CONSTANT_DIFFERENTIAL_PRESSURE,
        }
    ),
}
"""Control modes a stored setting may read back as, where it differs.

A MAGNA3 takes constant pressure (4) over the bus and reports it as constant
head (3) once it is the local setting. It also accepts 3 and 5 for the same
built-in differential pressure sensor.
"""


def local_modes(mode: ControlMode) -> frozenset[int]:
    """The control modes a stored ``mode`` may read back as in local."""
    return LOCAL_READBACK.get(mode, frozenset({mode}))


class ControlRequest(IntFlag):
    """Register 00101, the control request bits."""

    REMOTE_ACCESS = 1 << 0
    """Remote: the Modbus master controls the pump. Lost at power-up."""
    ON = 1 << 1
    RESET_ALARM = 1 << 2
    COPY_TO_LOCAL = 1 << 4
    """Copy the remote setting to the local one at the next Remote -> Local."""
    ENABLE_MAX_FLOW_LIMIT = 1 << 5


@dataclass(frozen=True)
class Setting:
    """A control mode and setpoint, as written to 00102 and 00104."""

    control_mode: ControlMode
    setpoint: int
    """0.01 % of the setpoint range (closed loop) or of nominal frequency
    (open loop): 5808 is 58.08 %, 4.5 m of head on a MAGNA3 in constant
    pressure."""

    def __post_init__(self) -> None:
        """Refuse a setpoint outside 0-100 %."""
        if not 0 <= self.setpoint <= 10000:
            raise ValueError(f"setpoint {self.setpoint} is outside 0-10000")

    def __str__(self) -> str:
        """E.g. "constant_pressure 58.08 %"."""
        return f"{self.control_mode.name.lower()} {self.setpoint / 100:.2f} %"


@dataclass(frozen=True)
class ControlState:
    """What the store sequence checks, read in one go."""

    remote: bool
    """00201 bit 8."""
    on: bool
    """00201 bit 9."""
    copy_to_local: bool
    """00201 bit 1, the CopyToLocal status."""
    control_mode: int | None
    """00203, raw: the local mode in local, the remote one in remote."""
    setpoint: int | None
    """00338, the user setpoint, in 0.01 %."""
    control_source: int | None
    """00225, raw."""
    watchdog: int | None
    """00012, 0 when the watchdog is disabled."""

    def holds(self, setting: Setting) -> bool:
        """Whether the pump runs ``setting`` as its own local setting."""
        return (
            not self.remote
            and self.control_mode in local_modes(setting.control_mode)
            and self.setpoint is not None
            and abs(self.setpoint - setting.setpoint) <= SETPOINT_TOLERANCE
        )

    def runs_remote(self, setting: Setting) -> bool:
        """Whether the pump runs ``setting`` in remote."""
        return (
            self.remote
            and self.control_mode == setting.control_mode
            and self.setpoint is not None
            and abs(self.setpoint - setting.setpoint) <= SETPOINT_TOLERANCE
        )

    def __str__(self) -> str:
        """One line for a log."""
        return (
            f"remote {int(self.remote)}, on {int(self.on)}, "
            f"mode {self.control_mode}, setpoint {self.setpoint}, "
            f"source {self.control_source}, copy {int(self.copy_to_local)}"
        )


class StoreOutcome(StrEnum):
    """How a store ended."""

    STORED = "stored"
    """The pump holds the setting locally, verified."""
    ALREADY_HELD = "already_held"
    """The pump already held the setting; nothing was written."""
    PUMP_IN_REMOTE = "pump_in_remote"
    """Refused: the pump is in remote, so something else is driving it."""
    WATCHDOG_ENABLED = "watchdog_enabled"
    """Refused: the Modbus watchdog could drop the pump to local mid-store."""
    REMOTE_NOT_TAKEN = "remote_not_taken"
    """The pump didn't run the setting in remote; handed back, nothing stored."""
    COPY_NOT_SET = "copy_not_set"
    """The CopyToLocal bit didn't set; handed back, nothing stored."""
    NOT_STORED = "not_stored"
    """The sequence ran but the local setting doesn't read back as written."""

    @property
    def ok(self) -> bool:
        """Whether the pump now holds the setting."""
        return self in (StoreOutcome.STORED, StoreOutcome.ALREADY_HELD)

    @property
    def wrote(self) -> bool:
        """Whether anything was written to the pump."""
        return self not in _REFUSALS


_REFUSALS = frozenset(
    {
        StoreOutcome.ALREADY_HELD,
        StoreOutcome.PUMP_IN_REMOTE,
        StoreOutcome.WATCHDOG_ENABLED,
    }
)


@dataclass(frozen=True)
class StoreResult:
    """The outcome of ``store_setting``, with what the pump read before and after."""

    outcome: StoreOutcome
    setting: Setting
    before: ControlState
    after: ControlState
    copy_bits: tuple[tuple[str, bool], ...] = ()
    """The CopyToLocal status bit after each step, for the log."""

    def __str__(self) -> str:
        """One line for a log: outcome, setting, before and after."""
        text = f"{self.outcome}: {self.setting}; was [{self.before}]"
        if self.outcome.wrote:
            text += f", now [{self.after}]"
        if self.copy_bits:
            bits = ", ".join(f"{step} {int(bit)}" for step, bit in self.copy_bits)
            text += f" (copy bit after each step: {bits})"
        return text


class ClearOutcome(StrEnum):
    """How a CopyToLocal clear ended."""

    CLEARED = "cleared"
    NOT_SET = "not_set"
    """The bit wasn't set; nothing was written."""
    SKIPPED = "skipped"
    """The pump wasn't local on the expected setting; nothing was written."""
    STILL_SET = "still_set"
    """The round trip ran (or was handed back) and the bit is still set."""
    SETTING_CHANGED = "setting_changed"
    """The pump no longer holds the setting afterwards."""


@dataclass(frozen=True)
class ClearResult:
    """The outcome of ``clear_copy_to_local``."""

    outcome: ClearOutcome
    before: ControlState
    after: ControlState

    def __str__(self) -> str:
        """One line for a log: outcome, before and after."""
        return f"{self.outcome}: was [{self.before}], now [{self.after}]"


@dataclass(frozen=True)
class StoreTiming:
    """Seconds to let the pump settle after each write, before reading back.

    The defaults are what stored settings on a MAGNA3 reliably.
    """

    remote: float = 8.0
    """After 00101 = remote + on."""
    copy: float = 6.0
    """After 00101 = remote + on + CopyToLocal."""
    transition: float = 10.0
    """After 00101 = on + CopyToLocal, the Remote -> Local copy."""
    local: float = 8.0
    """After 00101 = 0."""


def _on_off(state: ControlState) -> ControlRequest:
    """The OnOffReq bit that keeps the pump as it is: on/off is copied too."""
    return ControlRequest.ON if state.on else ControlRequest(0)


async def read_control_state(pump: GrundfosPump) -> ControlState:
    """Read the watchdog, status and data blocks, and pick out the control state.

    Raises ``ModbusError`` if the pump doesn't answer.
    """
    [watchdog] = await pump.modbus_unit.read_holding_registers(WATCHDOG, 1)
    await pump.status.async_update()
    await pump.data.async_update()
    status, data = pump.status, pump.data
    user_setpoint = data.user_setpoint
    return ControlState(
        remote=bool(status.flag(PumpStatus.REMOTE)),
        on=bool(status.flag(PumpStatus.ON)),
        copy_to_local=bool(status.flag(PumpStatus.COPY_TO_LOCAL)),
        control_mode=status.control_mode_raw,
        setpoint=None if user_setpoint is None else round(user_setpoint * 100),
        control_source=status.control_source_raw,
        watchdog=watchdog,
    )


async def _write_context(pump: GrundfosPump, setting: Setting) -> None:
    await pump.modbus_unit.write_registers(
        CONTROL_CONTEXT, [int(setting.control_mode), 0, setting.setpoint]
    )


async def _request(pump: GrundfosPump, request: int, settle: float) -> ControlState:
    await pump.modbus_unit.write_register(CONTROL, int(request))
    await asyncio.sleep(settle)
    return await read_control_state(pump)


async def store_setting(
    pump: GrundfosPump, setting: Setting, timing: StoreTiming | None = None
) -> StoreResult:
    """Store ``setting`` as the pump's local setting, and verify it.

    Takes about half a minute with the default timing. Raises ``ModbusError``
    if the pump stops answering part way, for instance when it loses power;
    a remote setting is lost with the power, so the pump then comes back on
    its local setting, stored or not.
    """
    timing = timing or StoreTiming()
    before = await read_control_state(pump)

    def result(
        outcome: StoreOutcome,
        after: ControlState | None = None,
        bits: list[tuple[str, bool]] | None = None,
    ) -> StoreResult:
        return StoreResult(outcome, setting, before, after or before, tuple(bits or ()))

    if before.remote:
        return result(StoreOutcome.PUMP_IN_REMOTE)
    if before.holds(setting):
        return result(StoreOutcome.ALREADY_HELD)
    if before.watchdog:
        return result(StoreOutcome.WATCHDOG_ENABLED)

    on_off = _on_off(before)
    remote = ControlRequest.REMOTE_ACCESS | on_off
    copy = ControlRequest.COPY_TO_LOCAL
    bits = [("start", before.copy_to_local)]
    await _write_context(pump, setting)
    state = await _request(pump, remote, timing.remote)
    bits.append(("remote", state.copy_to_local))
    if not state.runs_remote(setting):
        await pump.modbus_unit.write_register(CONTROL, 0)
        return result(StoreOutcome.REMOTE_NOT_TAKEN, state, bits)

    state = await _request(pump, remote | copy, timing.copy)
    bits.append(("copy requested", state.copy_to_local))
    if not state.copy_to_local:
        await pump.modbus_unit.write_register(CONTROL, 0)
        return result(StoreOutcome.COPY_NOT_SET, state, bits)

    state = await _request(pump, on_off | copy, timing.transition)
    bits.append(("to local", state.copy_to_local))
    state = await _request(pump, 0, timing.local)
    bits.append(("local", state.copy_to_local))
    stored = state.holds(setting) and state.on == before.on
    outcome = StoreOutcome.STORED if stored else StoreOutcome.NOT_STORED
    return result(outcome, state, bits)


async def clear_copy_to_local(
    pump: GrundfosPump, setting: Setting, timing: StoreTiming | None = None
) -> ClearResult:
    """Clear a CopyToLocal status bit left latched by a store of ``setting``.

    One Remote -> Local round trip with the copy request off, writing the
    setting the pump already holds, so the local setting stays as it is.
    Writes nothing unless the pump is local, holds ``setting``, has the bit
    set and the watchdog off.
    """
    timing = timing or StoreTiming()
    before = await read_control_state(pump)
    if not before.copy_to_local:
        return ClearResult(ClearOutcome.NOT_SET, before, before)
    if before.watchdog or not before.holds(setting):
        return ClearResult(ClearOutcome.SKIPPED, before, before)

    await _write_context(pump, setting)
    remote = ControlRequest.REMOTE_ACCESS | _on_off(before)
    state = await _request(pump, remote, timing.remote)
    took = state.runs_remote(setting)
    state = await _request(pump, 0, timing.local)
    if not state.holds(setting):
        outcome = ClearOutcome.SETTING_CHANGED
    elif took and not state.copy_to_local:
        outcome = ClearOutcome.CLEARED
    else:
        outcome = ClearOutcome.STILL_SET
    return ClearResult(outcome, before, state)
