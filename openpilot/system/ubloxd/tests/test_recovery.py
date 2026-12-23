import unittest

from openpilot.system.ubloxd.recovery import Recovery


class TestGnssRecovery(unittest.TestCase):
  def test_stalled_receiver_reinits_with_bounded_backoff(self):
    rec = Recovery(0.0)
    self.assertIsNone(rec.update(0.0, True))
    self.assertIsNone(rec.update(4.9, False))
    self.assertEqual(rec.update(5.0, False), "reinit")
    self.assertEqual(rec.retry_at, 35.0)
    self.assertEqual(rec.resets, 1)

    self.assertIsNone(rec.update(34.9, False))
    self.assertEqual(rec.update(35.0, False), "reinit")
    self.assertEqual(rec.retry_at, 155.0)
    self.assertIsNone(rec.update(154.0, False))
    self.assertEqual(rec.update(155.0, False), "reinit")
    self.assertEqual(rec.retry_at, 755.0)
    self.assertEqual(rec.resets, 3)

  def test_sixty_seconds_of_valid_data_resets_backoff(self):
    rec = Recovery(0.0)
    rec.update(0.0, True)
    rec.update(5.0, False)
    self.assertEqual(rec.resets, 1)
    for t in range(10, 71):
      rec.update(float(t), True)
    self.assertEqual(rec.resets, 0)

  def test_window_zero_bytes_are_not_serial_data(self):
    rec = Recovery(0.0)
    self.assertEqual(rec.update(5.0, False), "reinit")

  def test_weak_fix_refreshes_time_without_receiver_reset(self):
    rec = Recovery(0.0)
    self.assertIsNone(rec.update(0.0, True, False))
    self.assertIsNone(rec.update(119.0, True, False))
    self.assertEqual(rec.update(120.0, True, False), "assist")
    self.assertEqual(rec.aid_at, 720.0)
    self.assertIsNone(rec.update(719.0, True, False))
    self.assertEqual(rec.update(720.0, True, False), "assist")
    self.assertEqual(rec.aids, 2)
    self.assertIsNone(rec.update(1320.0, True, False))

  def test_good_fix_clears_assist_budget(self):
    rec = Recovery(0.0)
    rec.update(120.0, True, False)
    self.assertEqual(rec.aids, 1)
    rec.update(121.0, True, True)
    self.assertEqual(rec.aids, 0)
    self.assertEqual(rec.last_fix, 121.0)


if __name__ == "__main__":
  unittest.main()
