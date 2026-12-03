# Written by Claude, guided by Chris.
"""A MAGNA3's control behaviour, on top of the mock unit's registers.

Models what was seen on a live MAGNA3 through a CIM 500:

- 00101 bit 0 puts the pump in remote, running 00102 and 00104; the
  CopyToLocal status bit follows the 00101 copy request while remote;
- a Remote -> Local transition with the copy request on stores the remote
  setting as the local one (constant pressure reads back as constant head,
  the setpoint a count lower) and leaves the CopyToLocal bit latched;
- one without the copy request goes back to the local setting and clears it;
- a power cycle loses remote.
"""

from __future__ import annotations

from modbus_connection.mock import MockModbusUnit, WriteEvent

ROTATING, COUNTERCLOCKWISE, ON, REMOTE, COPY = 1 << 6, 1 << 7, 1 << 9, 1 << 8, 1 << 1
AT_MAX_SPEED = 1 << 13


class Magna3:
    """Drive the status, mode and setpoint registers from control writes."""

    def __init__(self, unit: MockModbusUnit, mode: int = 7, setpoint: int = 6381):
        self.unit = unit
        self.local = (mode, setpoint)
        self.local_on = True
        """On/off as stored in the pump's own setting."""
        self.remote = False
        self.on = True
        self.copy_bit = False
        self.takes_remote = True
        """False: the pump ignores remote, as if it refused the setting."""
        self.copy_sets = True
        """False: the CopyToLocal bit never sets."""
        self.copy_stores = True
        """False: the copy doesn't reach the EEPROM."""
        self.clear_works = True
        """False: the latched CopyToLocal bit survives a clean Remote -> Local."""
        self.writes: list[tuple[int, list[int]]] = []
        unit.holding[11] = 0  # 00012 watchdog off
        for address in range(100, 104):
            unit.holding[address] = 0
        unit.on_write(self._on_write)
        self._publish()

    @property
    def control_writes(self) -> list[int]:
        """The values written to 00101, in order."""
        return [values[0] for address, values in self.writes if address == 100]

    def power_cycle(self) -> None:
        """Mains off and on: remote and the control block are lost."""
        self.remote = False
        for address in range(100, 104):
            self.unit.holding[address] = 0
        self._publish()

    def _holding(self, address: int) -> int:
        value = self.unit.holding[address]
        assert isinstance(value, int)
        return value

    def _on_write(self, event: WriteEvent) -> None:
        self.writes.append((event.address, [int(v) for v in event.values]))
        if event.address != 100:
            return
        request = self._holding(100)
        remote_request, copy_request = bool(request & 1), bool(request & 16)
        if remote_request and self.takes_remote:
            self.remote = True
            self.on = bool(request & 2)
            stuck = self.copy_bit and not self.clear_works
            self.copy_bit = (copy_request and self.copy_sets) or stuck
        elif self.remote:
            self.remote = False
            if copy_request and self.copy_bit:
                if self.copy_stores:
                    mode, setpoint = self._holding(101), self._holding(103)
                    self.local = (3 if mode == 4 else mode, setpoint - 1)
                    self.local_on = bool(request & 2)
            elif self.clear_works:
                self.copy_bit = False
            self.on = self.local_on
        self._publish()

    def _publish(self) -> None:
        holding = self.unit.holding
        flags = ROTATING | COUNTERCLOCKWISE | AT_MAX_SPEED
        flags |= (ON if self.on else 0) | (REMOTE if self.remote else 0)
        flags |= COPY if self.copy_bit else 0
        holding[200] = flags
        if self.remote:
            holding[202], holding[337] = self._holding(101), self._holding(103)
            holding[224] = 2  # bus
        else:
            holding[202], holding[337] = self.local
            holding[224] = 1  # display
