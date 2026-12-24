import unittest

from openpilot.sunnypilot.selfdrive.car.tesla_car_elevation import (
  ELEVATION_ADDR, ELEVATION_KEY, HEARTBEAT_NS, MAX_AGE_NS, TeslaCarElevation,
  decode_mcu_elevation, read_tesla_car_elevation,
)


def _raw(value: float) -> bytes:
  return int(round(value * 10)).to_bytes(4, "little", signed=True)


class _FakeParams:
  def __init__(self):
    self.store = {}
    self.writes = 0

  def put(self, key, value):
    self.store[key] = dict(value)
    self.writes += 1

  def get(self, key):
    return self.store.get(key)


class TestTeslaCarElevation(unittest.TestCase):
  def test_decode_signed_little_endian_tenths(self):
    self.assertEqual(decode_mcu_elevation(_raw(123.4)), 123.4)
    self.assertEqual(decode_mcu_elevation(_raw(-12.3)), -12.3)

  def test_decode_rejects_short_or_out_of_range(self):
    self.assertIsNone(decode_mcu_elevation(b"\x01\x02\x03"))
    self.assertIsNone(decode_mcu_elevation(_raw(90000.0)))
    self.assertIsNone(decode_mcu_elevation(_raw(-1000.0)))

  def test_observe_publishes_bus_zero_and_one_frames(self):
    params = _FakeParams()
    obs = TeslaCarElevation(params)
    obs.observe([(1000, [(ELEVATION_ADDR, _raw(45.6), 0)])])
    self.assertEqual(params.store[ELEVATION_KEY], {"elevation": 45.6, "mono_time": 1000, "bus": 0})
    self.assertEqual(read_tesla_car_elevation(params, 1000 + MAX_AGE_NS), 45.6)

    obs.observe([(2000, [(ELEVATION_ADDR, _raw(-10.2), 1)])])
    self.assertEqual(params.store[ELEVATION_KEY]["elevation"], -10.2)
    self.assertEqual(params.store[ELEVATION_KEY]["bus"], 1)

  def test_observe_rejects_echo_and_unrelated_frames(self):
    params = _FakeParams()
    obs = TeslaCarElevation(params)
    obs.observe([(1000, [
      (ELEVATION_ADDR, _raw(45.6), 0x80),
      (ELEVATION_ADDR, _raw(45.6), 2),
      (0x123, _raw(45.6), 0),
    ])])
    self.assertEqual(params.writes, 0)
    self.assertEqual(params.store, {})

  def test_heartbeat_and_change_throttle(self):
    params = _FakeParams()
    obs = TeslaCarElevation(params)
    obs.observe([(1000, [(ELEVATION_ADDR, _raw(45.6), 0)])])
    obs.observe([(1000 + 100_000_000, [(ELEVATION_ADDR, _raw(45.6), 0)])])
    self.assertEqual(params.writes, 1)
    obs.observe([(1000 + HEARTBEAT_NS, [(ELEVATION_ADDR, _raw(45.6), 0)])])
    self.assertEqual(params.writes, 2)
    obs.observe([(1000 + HEARTBEAT_NS + 10_000_000, [(ELEVATION_ADDR, _raw(45.8), 0)])])
    self.assertEqual(params.writes, 3)
    self.assertEqual(params.store[ELEVATION_KEY]["elevation"], 45.8)

  def test_reader_rejects_stale_or_malformed_values(self):
    params = _FakeParams()
    obs = TeslaCarElevation(params)
    obs.observe([(1000, [(ELEVATION_ADDR, _raw(45.6), 0)])])
    self.assertIsNone(read_tesla_car_elevation(params, 1000 + MAX_AGE_NS + 1))
    self.assertIsNone(read_tesla_car_elevation(params, 999))
    self.assertIsNone(read_tesla_car_elevation(_FakeParams(), 1000))
    params.store[ELEVATION_KEY] = {"elevation": "bad", "mono_time": 1}
    self.assertIsNone(read_tesla_car_elevation(params, 1000))


if __name__ == "__main__":
  unittest.main()
