# Tesla CH BLE turn-signal input

## Routing

ESP32-S3-CAN-2CH observes CH CAN and notifies C3 over BLE. C3 interprets the intent;
`card` sends a bounded SCCM turn-signal request through Panda on C3's VEHICLE bus
(bus 1). Existing C3 CAN functions keep their current routes. ESP32 does not send
these turn-signal frames and needs no BLE downlink or firmware change for this path.

Assumptions: CH observation belongs to ESP32; native SCCM frames are physically
available on C3 bus 1; automatic requests apply only while SP owns lateral control.

This is disabled by default. `TeslaBleTurnSignalDevice` is an explicit, paired
ESP32 identity address. The setting is local to this device, without backup migration.
A nonempty setting also requires manual confirmation for sunnypilot lane changes
for the entire route. It does not change `CarControl.leftBlinker/rightBlinker` or
synthesize `CarState`.

## Firmware protocol

The Kimi source supplied at `/Users/mile/kimi/esp32` exposes service
`6e400001-b5a3-f393-e0a9-e50e54dccaec` and NOTIFY characteristic
`6e400003-b5a3-f393-e0a9-e50e54dccaec`. Each notification is 16 bytes:

| Offset | Field |
| --- | --- |
| 0..3 | CAN ID, unsigned little endian |
| 4 | DLC, 0..8 |
| 5 | Flags: bit 0 extended, bit 1 RTR |
| 6..13 | CAN payload, 8 bytes |
| 14..15 | Reserved, zero |

Only standard, non-RTR `0x24A` with DLC 8 supplies an intent:
`payload[7] & 3`: 0/1 neutral, 2 left, 3 right. The same numeric ID with DLC 4 is
not this signal. Enable CH CAN BLE forwarding and the `0x24A` filter in ESP32,
and verify its physical CH wiring and the signal definition for the actual car.

The firmware does not provide a source timestamp or sequence number. C3 expiry
uses local receipt time and cannot establish the original CAN frame age or detect
all replay/loss in the BLE source. Reconnection requires neutral followed by a
new directional intent; an already-active intent at connection is ignored.

## Output bounds

- Requires Tesla with detected VEHICLE bus, valid native CAN, enabled SP lateral
  control, and a matching fresh BLE peer sample (at most 2 seconds).
- Requires a checksum-valid, idle native `0x249`, DLC 4, on bus 1, at most 250 ms old;
  the first request waits at most 250 ms for a stock frame newer than the intent.
  Native `UI_warning` on bus 0 must be at most 500 ms old and show no prior indicator.
- Copies stock data, preserves unrelated bits, advances its 4-bit counter, changes
  only the stalk turn nibble (left 6/right 2), and regenerates its checksum.
- One pulse per neutral-to-direction transition, at most 350 ms, synchronized to
  changing stock counters and no faster than 20 ms. Pulse starts are at least 2 s apart.
- Manual stalk input, opposite indicators/hazards, directional blindspot, expired
  input or disengagement stops requests. Repeated directions do not retrigger.
  Neutral ends pending intent; it does not force-cancel the car's indicators.
- Panda independently requires the new safety bit `BLE_TURN_SIGNALS=4096`, a fresh
  unused native template, valid checksum, preserved fields, controls permission,
  no OEM lateral handoff, bounded rate/duration/count and consistent pulse direction.
  The retired validation flag does not grant TX. Default configurations still reject it.

Only the conventional SCCM stalk path is implemented. Missing/different stalk
frames cause no output; stalkless variants require separate captured-frame validation.

## Setup after bench deployment

Deploy the matching application and Panda safety firmware together while offroad.
Before changing the live device, verify its identity, active path/commits, Panda MCU
and current offroad/unengaged state, and preserve the actual device rollback image.
The host build and offline tests are not deployment or physical lamp proof.

1. In Bluetooth settings, enable Bluetooth and identify the ESP32. Pair that exact
   device with BlueZ, then use its paired identity address (not a name match).

   ```sh
   bluetoothctl --agent NoInputNoOutput
   # In bluetoothctl, pair only the verified ESP32 address:
   pair AA:BB:CC:DD:EE:FF
   info AA:BB:CC:DD:EE:FF
   quit
   ```
2. While offroad, set `TeslaBleTurnSignalDevice` to that address with `Params.put`.
   Empty string disables the feature. Restart the route so card, the BLE process
   and the manual-lane-change interlock share the same startup configuration.

   ```sh
   python -c 'from openpilot.common.params import Params; Params().put("TeslaBleTurnSignalDevice", "AA:BB:CC:DD:EE:FF", block=True)'
   ```
3. Verify receive-only output first:

   ```sh
   python -m openpilot.sunnypilot.selfdrive.car.tesla.ble_turn_intent --address AA:BB:CC:DD:EE:FF --seconds 30
   ```

4. With the vehicle isolated on the bench, check both intents, native templates,
   actual lamp behavior, driver override, hazards, disengagement and BLE loss.
   Verify Panda rejection counters and the active source/firmware hashes.

`ble_turn_intentd` starts onroad only for Tesla with the address configured. GATT
uses the existing Jeepney dependency. Subscription/connection errors terminate the
process, publish an invalid intent and use manager's normal crash-restart policy.

## Offline validation

```sh
python -m unittest openpilot.sunnypilot.selfdrive.car.tesla.tests.test_ble_turn_intent \
  openpilot.sunnypilot.selfdrive.car.tesla.tests.test_ble_turn_intentd \
  openpilot.sunnypilot.selfdrive.car.tesla.tests.test_ble_turn_signals \
  openpilot.system.ui.tests.test_bluetooth_manager \
  opendbc.safety.tests.test_tesla_ble_turn_signals opendbc.safety.tests.test_tesla
python -m openpilot.sunnypilot.selfdrive.car.tesla.tests.ble_turn_signals_e2e
scons --minimal openpilot/common/libparams_c.dylib openpilot/cereal/libcereal.a openpilot/cereal/services.h
scons --minimal panda/board/obj/panda.bin.signed panda/board/obj/panda_h7.bin.signed
```

Use `libparams_c.so` on Linux. The E2E check uses real IPC and the native Panda
safety library with simulated CAN input; it never opens a radio or sends vehicle CAN.
