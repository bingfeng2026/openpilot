"""Receive Kimi CH CAN notifications and decode the firmware's turn intent.

This receiver does not send CAN or alter carControl/carState.
"""

import argparse
import asyncio
import json
import struct
import time

SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e54dccaec"
TX_UUID = "6e400003-b5a3-f393-e0a9-e50e54dccaec"


def decode_notification(packet: bytes) -> dict:
  if len(packet) != 16:
    raise ValueError("Expected a 16-byte Kimi CH CAN notification")
  address, dlc, flags = struct.unpack_from("<IBB", packet)
  maximum_id = 0x1FFFFFFF if flags & 1 else 0x7FF
  if dlc > 8 or flags > 3 or address > maximum_id or packet[14:16] != b"\0\0":
    raise ValueError("Invalid Kimi CH CAN ID, DLC, flags or reserved bytes")
  payload = packet[6:6 + dlc]
  frame = {"id": address, "dlc": dlc, "flags": flags, "data": payload.hex()}
  if address == 0x24A and flags == 0 and dlc == 8:
    frame["turn_intent"] = ("none", "none", "left", "right")[payload[7] & 3]
  return frame


async def receive(address: str, seconds: float):
  from bleak import BleakClient

  failed = asyncio.get_running_loop().create_future()

  def notify(_characteristic, data):
    if failed.done():
      return
    try:
      frame = decode_notification(data)
    except ValueError as error:
      failed.set_exception(error)
      return
    print(json.dumps({"received_ns": time.monotonic_ns(), **frame}), flush=True)

  def disconnected(_client):
    if not failed.done():
      failed.set_exception(ConnectionError("Kimi ESP32 BLE disconnected"))

  try:
    async with BleakClient(address, disconnected_callback=disconnected) as client:
      if client.services.get_service(SERVICE_UUID) is None:
        raise ValueError("The selected device does not expose the Kimi CH CAN service")
      await client.start_notify(TX_UUID, notify)
      print(json.dumps({"type": "connected", "address": address}), flush=True)
      try:
        await asyncio.wait_for(asyncio.shield(failed), seconds)
      except TimeoutError:
        pass
  finally:
    if failed.done() and not failed.cancelled():
      failed.exception()
    failed.cancel()


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--address", required=True, help="Explicit ESP32 BLE address from Bluetooth settings")
  parser.add_argument("--seconds", type=float, default=30)
  args = parser.parse_args()
  if args.seconds <= 0:
    parser.error("--seconds must be positive")
  asyncio.run(receive(args.address, args.seconds))
