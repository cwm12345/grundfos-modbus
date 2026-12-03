<!-- Written by Claude, guided by Chris. -->

# grundfos-modbus

Read Grundfos pumps through a CIM 200 / CIM 500 Modbus module, as typed Python
objects, and store a pump's own control mode and setpoint, on top of
[modbus-connection](https://github.com/home-assistant-libs/modbus-connection).

## Supported devices

The register map is Grundfos' "Modbus for Grundfos pumps" functional profile
(document 6012947), which covers MAGNA3 and MAGNA3-D circulators, E-pumps with
MGE motors (TPE, NBE, NKE, CRE and so on) and CUE drives, fitted with a CIM
200 (Modbus RTU) or CIM 500 (Modbus TCP) module.

It has been run against one **MAGNA3 40-80 F with a CIM 500** on Modbus TCP.
Other pumps in the profile should work but are untested.

## CIM 500 setup notes

- Set the module's rotary switch to **1 (Modbus TCP)**. It ships at 0
  (PROFINET), where its IP fields are read-only. Changing the switch resets the
  module's network settings to the factory address.
- The module has two addresses: the **web server** (factory 192.168.1.100,
  login admin / Grundfos, which forces a new password) and a separate
  **Modbus TCP** address, set on the "Real Time Ethernet Protocol" page once
  the switch is at 1. Modbus is on port 502; the unit ID is ignored.
- The module is powered by the pump. If the pump's supply is switched (by a
  zone relay, say), the module is unreachable whenever the pump is off.

## What it covers

| Component | Registers | What |
| :--- | :--- | :--- |
| `cim` | 00021-00037 | Module version, GENIbus link counters, the product's unit family/type (decoded to a name such as "MAGNA3"), product software version and date |
| `status` | 00201-00225 | Status bits (on, rotating, alarm, warning, at max speed...), process feedback, control and operating mode, alarm and warning codes, feedback sensor unit and range, frequency limits, setpoint range, flow-estimation state, PI gains, control source |
| `data` | 00301-00362 | Head, flow, relative performance, speed, frequency, setpoints, motor current, DC-link voltage, power, temperatures, specific energy, operating/powered hours, energy, starts, differential and remote pressures, flow limit, the heat meter and pumped volume |

Each component is one block read, three requests per update. The module
answers both function code 3 and 4 for these blocks; this library uses 3.

Decoding conventions:

- A register the pump doesn't supply reads 0xFFFF (0xFFFFFFFF for 32-bit
  values) and decodes to `None`.
- Temperatures arrive in hundredths of a kelvin and decode to °C.
- Codes decode to `ControlMode`, `OperationMode`, `AlarmCode`,
  `ControlSource`, `FlowEstimationState` and `FeedbackSensorUnit`; a code the
  profile doesn't list stays a plain `int`. Status bits decode to the
  `PumpStatus` flag.
- `data.has_heat_meter` is true only when heat power is available. Without a
  second temperature sensor the heat energy counters read 0, not "not
  available".

## Storing a setting

Reading is all `async_update` does. One thing writes: `async_store_setting`
changes the pump's **own** (local) control mode and setpoint, the ones it
runs after every power-up, through the profile's control block (00101-00104)
and its CopyToLocal function.

```python
from grundfos_modbus import ControlMode, Setting, StoreOutcome

result = await pump.async_store_setting(Setting(ControlMode.CONSTANT_PRESSURE, 5808))
if result.outcome is not StoreOutcome.STORED:
    print(result)  # what it refused, or which check failed, and the pump's state
```

The setpoint is in 0.01 % of the setpoint range (closed loop) or of nominal
frequency (open loop), as the profile writes it: 5808 is 58.08 %. The sequence
takes about half a minute:

1. Read the pump. Do nothing if it already holds the setting. Refuse if it is
   in remote (something else is driving it) or has the Modbus watchdog on.
2. Write the control mode, auto operation and setpoint (00102-00104), then
   00101 = remote + on/off, and check the pump runs the setting in remote.
3. 00101 = remote + on/off + CopyToLocal, and check the CopyToLocal status
   bit (00201 bit 1) sets.
4. 00101 = on/off + CopyToLocal: the Remote -> Local transition, where the
   pump copies the setting into its EEPROM.
5. 00101 = 0, and check the pump reads the setting back in local.

The copy includes on/off, so every step sends the pump's own on/off as read
in step 1: a running pump stays running and a stopped one stays stopped.
(Stored settings on the live pump were all made running; storing to a
stopped pump is tested only against the simulator.)

If a check fails before the copy, it hands control back (00101 = 0) and
nothing is stored. A remote setting doesn't survive a power cycle, so a pump
that loses power part way comes back on its local setting.

MAGNA3 quirks, seen on a live pump:

- Constant pressure goes in as 4 and reads back as constant head (3) once
  stored, with the setpoint a count or two lower. `ControlState.holds` allows
  for both (`LOCAL_READBACK`, `SETPOINT_TOLERANCE`).
- The CopyToLocal status bit can stay latched after a store. While it is set,
  a later Remote -> Local switch would store whatever the bus set.
  `async_clear_copy_to_local` clears it with one Remote -> Local round trip
  with the copy request off and the same setting. Run it at a later power-up,
  not straight after the store.

The same sequence stored settings on the MAGNA3 40-80 F above several times.
Here it is tested against a simulator of that pump's behaviour.

## Installation

```
pip install grundfos-modbus
```

For Home Assistant, you don't need this directly: use the
[ha-grundfos](https://github.com/cwm12345/ha-grundfos) integration, which
includes a copy.

## Usage

```python
import asyncio

from modbus_connection import ModbusTcpParams
from modbus_connection.tmodbus import ModbusConnection
from grundfos_modbus import GrundfosPump


async def main() -> None:
    connection = ModbusConnection(ModbusTcpParams(host="192.168.1.50", port=502))
    try:
        pump = GrundfosPump(connection.for_unit(1))
        await pump.async_update()
        print(pump.cim.product, pump.status.control_mode)
        print(
            pump.data.volume_flow,
            "m³/h at",
            pump.data.head,
            "bar,",
            pump.data.power,
            "W",
        )
    finally:
        await connection.close()


asyncio.run(main())
```

Or from the command line: `uv run script/query.py 192.168.1.50`.

## Development

```
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

The tests run against modbus-connection's in-memory mock backend, seeded with
registers captured from a live MAGNA3. No hardware is needed.

## License

[Unlicense](LICENSE): public domain.
