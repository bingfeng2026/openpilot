import ctypes
from unittest.mock import patch

from openpilot.system.hardware.chestnut import flash


def _fake_ioctl(link_values):
  values = iter(link_values)
  calls = []

  def ioctl(_fd, _request, ctrl):
    calls.append(ctrl)
    if ctrl.request_type == 0xC0:
      ctypes.cast(ctrl.data, ctypes.POINTER(ctypes.c_ubyte))[0] = next(values)
    return 1

  return ioctl, calls


def test_set_pcie_power_off_checks_link_leaves_l0():
  with patch.object(flash, "find_chestnut", return_value=("/sys/test", None, None)), \
       patch.object(flash, "open_device", return_value=42), \
       patch.object(flash.fcntl, "ioctl") as ioctl_mock, \
       patch.object(flash.time, "sleep") as sleep, \
       patch.object(flash.os, "close") as close:

    # The initial read still sees L0; the next read confirms the rail is down.
    ioctl_mock.side_effect, calls = _fake_ioctl([0x78, 0x11])
    assert flash.set_pcie_power(False)
    assert len(calls) == 3
    power = calls[0]
    assert (power.request_type, power.request, power.value) == (0x40, 0xF3, 0)
    assert all(c.request_type == 0xC0 and c.request == 0xE4 for c in calls[1:])
    sleep.assert_called_once_with(0.5)
    close.assert_called_once_with(42)


def test_set_pcie_power_on_retries_until_link_l0():
  with patch.object(flash, "find_chestnut", return_value=("/sys/test", None, None)), \
       patch.object(flash, "open_device", return_value=42), \
       patch.object(flash.fcntl, "ioctl") as ioctl_mock, \
       patch.object(flash.time, "sleep") as sleep, \
       patch.object(flash.os, "close"):

    ioctl_mock.side_effect, calls = _fake_ioctl([0x11, 0x78])
    assert flash.set_pcie_power(True)
    assert len(calls) == 3
    power = calls[0]
    assert (power.request_type, power.request, power.value) == (0x40, 0xF3, 1)
    sleep.assert_called_once_with(0.1)


def test_set_pcie_power_false_if_link_never_leaves_l0():
  with patch.object(flash, "find_chestnut", return_value=("/sys/test", None, None)), \
       patch.object(flash, "open_device", return_value=42), \
       patch.object(flash.fcntl, "ioctl") as ioctl_mock, \
       patch.object(flash.time, "sleep"), \
       patch.object(flash.os, "close"):

    ioctl_mock.side_effect, calls = _fake_ioctl([0x78] * 4)
    assert not flash.set_pcie_power(False)
    assert len(calls) == 5


def test_set_pcie_power_without_chestnut():
  with patch.object(flash, "find_chestnut", return_value=(None, None, None)):
    assert not flash.set_pcie_power(False)
