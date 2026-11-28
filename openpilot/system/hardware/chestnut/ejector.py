"""Offroad power management for the Chestnut (ASM2464) eGPU PCIe rail.

The rail stays powered after modeld brings the link up, so a parked device keeps
drawing the eGPU's idle power and spinning its fans until the next reboot. This
module powers the rail down through the volatile F3 control once the device is
parked and no process is using the GPU, and leaves the next modeld start to
bring the link back up.
"""
import os
import threading
import time

from openpilot.common.hardware.usb import is_chestnut_runtime_device
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.hardware.chestnut.flash import set_pcie_power

GPU_USER_MARKERS = ("modeld", "ModelState", "DEV=USB+AMD")
GPU_USER_EXCLUDES = ("warmup",)
WAIT_FOR_USERS_TIMEOUT = 10.0


def gpu_users() -> list[str]:
  users = []
  try:
    entries = os.listdir("/proc")
  except OSError:
    return users
  for entry in entries:
    if not entry.isdigit() or int(entry) == os.getpid():
      continue
    try:
      with open(f"/proc/{entry}/cmdline", "rb") as f:
        cmdline = f.read().replace(b"\0", b" ").decode("utf-8", errors="replace").strip()
    except OSError:
      continue
    if any(marker in cmdline for marker in GPU_USER_EXCLUDES):
      continue
    if any(marker in cmdline for marker in GPU_USER_MARKERS):
      users.append(f"{entry}: {cmdline[:200]}")
  return users


class ChestnutEjector:
  """Power the eGPU rail down offroad once the dock is known to wake again."""

  def __init__(self, params: Params):
    self.params = params
    self.thread: threading.Thread | None = None
    self.auto_power_down_attempted = False

  def wake_capable(self, usb_state: list[dict]) -> bool:
    serials = self.params.get("ChestnutWakeCapableSerials") or []
    if not isinstance(serials, list):
      return False
    serial = next((d.get("serial", "") for d in usb_state if is_chestnut_runtime_device(d)), "")
    return bool(serial) and serial in serials

  def _power_down(self, automatic: bool) -> None:
    try:
      deadline = time.monotonic() + WAIT_FOR_USERS_TIMEOUT
      while True:
        users = gpu_users()
        if not users:
          break
        if time.monotonic() >= deadline:
          raise RuntimeError(f"eGPU is still in use: {users}")
        time.sleep(0.1)
      if not self.params.get_bool("IsOffroad"):
        raise RuntimeError("eGPU power down requires offroad")
      if not set_pcie_power(False):
        raise RuntimeError("F3 power down left the PCIe link up")
      self.params.put("UsbGpuEjectStatus", "safe")
      self.params.remove("UsbGpuEjectError")
      cloudlog.event("chestnut power down done", automatic=automatic, error=False)
    except Exception as exc:  # noqa: BLE001
      self.params.put("UsbGpuEjectStatus", "error")
      self.params.put("UsbGpuEjectError", str(exc)[:300])
      cloudlog.event("chestnut power down done", automatic=automatic, error=True, message=str(exc)[:300])

  def _start(self, automatic: bool) -> None:
    self.thread = threading.Thread(target=self._power_down, kwargs={"automatic": automatic}, daemon=True,
                                   name="chestnut-power-down" if automatic else "chestnut-eject")
    self.thread.start()

  def update(self, offroad: bool, usb_state: list[dict], *, auto_power_down: bool = False) -> None:
    runtime_detected = any(is_chestnut_runtime_device(d) for d in usb_state)

    if self.params.get_bool("UsbGpuEjectRequest"):
      self.params.remove("UsbGpuEjectRequest")
      if not offroad:
        self.params.put("UsbGpuEjectStatus", "error")
        self.params.put("UsbGpuEjectError", "eGPU can only be powered down while offroad")
        return
      if self.thread is not None and self.thread.is_alive():
        return
      self.params.remove("UsbGpuEjectError")
      self.params.put("UsbGpuEjectStatus", "ejecting")
      self.auto_power_down_attempted = True
      self._start(automatic=False)
      return

    if not offroad or not runtime_detected:
      self.auto_power_down_attempted = False

    if not (auto_power_down and offroad and self.params.get_bool("IsOffroad") and runtime_detected):
      return
    if self.auto_power_down_attempted or (self.thread is not None and self.thread.is_alive()):
      return
    if not self.wake_capable(usb_state):
      return

    self.auto_power_down_attempted = True
    self._start(automatic=True)
