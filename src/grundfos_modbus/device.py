# Written by Claude, guided by Chris.
"""The top-level object for a Grundfos pump with a CIM Modbus module."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from modbus_connection.model import Device, Raw, UpdateReport

from .cim import Cim
from .control import (
    ClearResult,
    ControlState,
    Setting,
    StoreResult,
    StoreTiming,
    clear_copy_to_local,
    read_control_state,
    store_setting,
)
from .data import Data
from .status import Status

if TYPE_CHECKING:
    from modbus_connection import ModbusUnit

__all__ = ["COMPONENTS", "GrundfosPump"]

COMPONENTS: tuple[str, ...] = ("cim", "status", "data")
"""The three read-only blocks; each is one block read."""


class GrundfosPump(Device):
    """A Grundfos pump read through a CIM 200 / CIM 500 Modbus module.

    Follows Grundfos' "Modbus for Grundfos pumps" functional profile, which
    covers MAGNA3 circulators, E-pumps with MGE motors (TPE, NBE, CRE and so
    on) and CUE drives. Hand it a ``ModbusUnit``; it owns no connection.
    A CIM 500 speaks Modbus TCP (rotary switch at 1) and ignores the unit ID;
    a CIM 200 speaks Modbus RTU.

    The module is powered by the pump, so it is unreachable whenever the pump
    is switched off at its supply.

    Reading is all ``async_update`` does. ``async_store_setting`` changes the
    pump's own control mode and setpoint; see ``grundfos_modbus.control``.
    """

    def __init__(self, unit: ModbusUnit) -> None:
        super().__init__(unit)
        self.cim = Cim(unit)
        self.status = Status(unit)
        self.data = Data(unit)

    async def async_update(self) -> UpdateReport:
        """Refresh all three blocks in one report."""
        return await self.async_poll(COMPONENTS)

    async def async_read_raw(self, names: Iterable[str] | None = None) -> Raw:
        """Every register this pump reads, undecoded, for diagnostics."""
        return await super().async_read_raw(COMPONENTS if names is None else names)

    async def async_read_control_state(self) -> ControlState:
        """Read what the store sequence checks: remote, on, copy bit, mode, setpoint."""
        return await read_control_state(self)

    async def async_store_setting(
        self, setting: Setting, timing: StoreTiming | None = None
    ) -> StoreResult:
        """Store a control mode and setpoint as the pump's own, and verify it."""
        return await store_setting(self, setting, timing)

    async def async_clear_copy_to_local(
        self, setting: Setting, timing: StoreTiming | None = None
    ) -> ClearResult:
        """Clear a CopyToLocal bit a store of ``setting`` left latched."""
        return await clear_copy_to_local(self, setting, timing)
