"""Car-side elevation bridge for the Tesla HUD.

The gateway broadcasts MCU_locationStatus2 (0x68). Its first four bytes are
signed little-endian MCU_elevation in 0.1 m units (tesla_can.dbc). Card is
already receiving raw CAN at 100 Hz, so decode it there and publish a small,
freshness-stamped value in memory Params. The UI falls back to GNSS altitude
when this signal is absent or stale.
"""
import math

from openpilot.common.params import Params

ELEVATION_ADDR = 0x068
ELEVATION_KEY = "TeslaCarElevation"
MIN_VALID_M = -600.0
MAX_VALID_M = 9000.0
HEARTBEAT_NS = 250_000_000
MAX_AGE_NS = 2_000_000_000


def decode_mcu_elevation(data: bytes) -> float | None:
  if len(data) < 4:
    return None
  raw = int.from_bytes(data[:4], "little", signed=True)
  elevation = raw / 10.0
  if not math.isfinite(elevation) or not MIN_VALID_M <= elevation <= MAX_VALID_M:
    return None
  return elevation


def read_tesla_car_elevation(mem_params, now_ns: int, max_age_ns: int = MAX_AGE_NS) -> float | None:
  try:
    sample = mem_params.get(ELEVATION_KEY)
    elevation = float(sample["elevation"])
    stamp = int(sample["mono_time"])
  except (KeyError, TypeError, ValueError, AttributeError):
    return None
  age = now_ns - stamp
  if not math.isfinite(elevation) or not MIN_VALID_M <= elevation <= MAX_VALID_M or not 0 <= age <= max_age_ns:
    return None
  return elevation


class TeslaCarElevation:
  def __init__(self, mem_params=None):
    self._params = mem_params if mem_params is not None else Params("/dev/shm/params")
    self._last_value: float | None = None
    self._last_publish_ns: int | None = None

  def observe(self, can_list) -> None:
    for mono_time, frames in can_list:
      for addr, dat, src in frames:
        # Received gateway frames only; never accept an echoed/transmitted frame.
        if addr != ELEVATION_ADDR or src & 0x80 or src not in (0, 1):
          continue
        elevation = decode_mcu_elevation(dat)
        if elevation is None:
          continue
        due = self._last_publish_ns is None or mono_time - self._last_publish_ns >= HEARTBEAT_NS
        changed = self._last_value is None or abs(elevation - self._last_value) >= 0.05
        if due or changed:
          self._params.put(ELEVATION_KEY, {"elevation": elevation, "mono_time": int(mono_time), "bus": int(src)})
          self._last_value = elevation
          self._last_publish_ns = int(mono_time)
