#!/usr/bin/env python3
import datetime
import json
import os
import signal
import sys
import time
import traceback

from openpilot.cereal import log
import openpilot.cereal.messaging as messaging
from openpilot.common.utils import atomic_write
from openpilot.common.params import Params, ParamKeyFlag
from openpilot.common.text_window import TextWindow
from openpilot.common.hardware import HARDWARE, PC
from openpilot.system.hardware.chestnut.flash import set_pcie_power
from openpilot.system.hardware.chestnut.ejector import RECOVERY_STATUS_PATH
from openpilot.system.manager.helpers import unblock_stdout, save_bootlog
from openpilot.system.manager.process import ensure_running
from openpilot.system.manager.process_config import managed_processes
from openpilot.system.athena.registration import register, UNREGISTERED_DONGLE_ID
from openpilot.common.swaglog import cloudlog, add_file_handler
from openpilot.common.version import get_build_metadata
from openpilot.common.hardware.hw import Paths

from openpilot.sunnypilot.system.params_migration import run_migration


def _read_chestnut_recovery_status() -> tuple[str, float]:
  try:
    with open(RECOVERY_STATUS_PATH, encoding="utf-8") as f:
      data = json.load(f)
    return str(data.get("status", "")), float(data.get("ts", 0.0))
  except (OSError, ValueError, TypeError):
    return "", 0.0


def manager_init() -> None:
  save_bootlog()

  build_metadata = get_build_metadata()

  params = Params()
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
  params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)
  params.clear_all(ParamKeyFlag.CLEAR_ON_IGNITION_ON)
  # if build_metadata.release_channel:
  #   params.clear_all(ParamKeyFlag.DEVELOPMENT_ONLY)

  # device boot mode
  if params.get("DeviceBootMode") == 1:  # start in Always Offroad mode
    params.put_bool("OffroadMode", True, block=True)

  # quick boot
  if params.get_bool("QuickBootToggle") and not PC:
    prebuilt_path = "/data/openpilot/prebuilt"
    if not os.path.exists(prebuilt_path):
      open(prebuilt_path, 'x').close()

  if params.get_bool("RecordFrontLock"):
    params.put_bool("RecordFront", True, block=True)

  if not PC:
    run_migration(params)
  if params.get_bool("AlwaysOnDMLock"):
    params.put_bool("AlwaysOnDM", True, block=True)

  # set unset params to their default value
  for k in params.all_keys():
    default_value = params.get_default_value(k)
    if default_value is not None and params.get(k) is None:
      params.put(k, default_value, block=True)

  # Create folders needed for msgq
  try:
    os.mkdir(Paths.shm_path())
  except FileExistsError:
    pass
  except PermissionError:
    print(f"WARNING: failed to make {Paths.shm_path()}")

  # set params
  serial = HARDWARE.get_serial()
  params.put("Version", build_metadata.openpilot.version, block=True)
  params.put("GitCommit", build_metadata.openpilot.git_commit, block=True)
  params.put("GitCommitDate", build_metadata.openpilot.git_commit_date, block=True)
  params.put("GitBranch", build_metadata.channel, block=True)
  params.put("GitRemote", build_metadata.openpilot.git_origin, block=True)
  params.put_bool("IsDevelopmentBranch", build_metadata.development_channel, block=True)
  params.put_bool("IsTestedBranch", build_metadata.tested_channel, block=True)
  params.put_bool("IsReleaseBranch", build_metadata.release_channel, block=True)
  params.put_bool("IsReleaseSpBranch", build_metadata.release_sp_channel, block=True)
  params.put("HardwareSerial", serial, block=True)

  # set dongle id
  reg_res = register(show_spinner=True)
  if reg_res:
    dongle_id = reg_res
  else:
    raise Exception(f"Registration failed for device {serial}")
  os.environ['DONGLE_ID'] = dongle_id  # Needed for swaglog
  os.environ['GIT_ORIGIN'] = build_metadata.openpilot.git_normalized_origin # Needed for swaglog
  os.environ['GIT_BRANCH'] = build_metadata.channel # Needed for swaglog
  os.environ['GIT_COMMIT'] = build_metadata.openpilot.git_commit # Needed for swaglog

  if not build_metadata.openpilot.is_dirty:
    os.environ['CLEAN'] = '1'

  # init logging
  cloudlog.bind_global(dongle_id=dongle_id,
                       version=build_metadata.openpilot.version,
                       origin=build_metadata.openpilot.git_normalized_origin,
                       branch=build_metadata.channel,
                       commit=build_metadata.openpilot.git_commit,
                       dirty=build_metadata.openpilot.is_dirty,
                       device=HARDWARE.get_device_type())

def manager_cleanup() -> None:
  # send signals to kill all procs
  for p in managed_processes.values():
    p.stop(block=False)

  # ensure all are killed
  for p in managed_processes.values():
    p.stop(block=True)

  cloudlog.info("everything is dead")


def manager_thread() -> None:
  cloudlog.bind(daemon="manager")
  cloudlog.info("manager start")
  cloudlog.info({"environ": os.environ})

  params = Params()

  ignore: list[str] = []
  if params.get("DongleId") in (None, UNREGISTERED_DONGLE_ID):
    ignore += ["manage_athenad", "uploader"]
  if os.getenv("NOBOARD") is not None:
    ignore.append("pandad")
  ignore += [x for x in os.getenv("BLOCK", "").split(",") if len(x) > 0]

  sm = messaging.SubMaster(['deviceState', 'carParams', 'pandaStates'], poll='deviceState')
  pm = messaging.PubMaster(['managerState'])

  params.put_bool("IsOffroad", True, block=True)
  ensure_running(managed_processes.values(), False, params=params, CP=sm['carParams'], not_run=ignore)

  started_prev = False
  ignition_prev = False
  chestnut_powered: bool | None = None
  chestnut_power_attempt = 0.
  chestnut_recovery_ts = 0.0
  chestnut_recovery_hold = False

  while True:
    sm.update(1000)

    started = sm['deviceState'].started

    if started and not started_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
    elif not started and started_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)

    ignition = any(ps.ignitionLine or ps.ignitionCan for ps in sm['pandaStates'] if ps.pandaType != log.PandaState.PandaType.unknown)
    if ignition and not ignition_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_IGNITION_ON)

    # A successful parked F3 recovery deliberately leaves the rail powered so
    # the retrained link is ready for the next drive. Consume each recovery
    # event once and hold power offroad until the next onroad transition.
    chestnut_present = sm['deviceState'].chestnutPresent
    recovery_status, recovery_ts = _read_chestnut_recovery_status()
    if (chestnut_present and not started and recovery_status == "recovered" and
        recovery_ts > 0.0 and recovery_ts != chestnut_recovery_ts):
      chestnut_recovery_ts = recovery_ts
      chestnut_recovery_hold = True
      chestnut_powered = True
      cloudlog.info("chestnut recovery holds rail powered offroad")
    if started:
      chestnut_recovery_hold = False

    # Chestnut's PCIe/GPU rails draw power and spin fans while parked. Keep
    # them powered only while the vehicle is started, and track power against
    # `started` so ensure_running() cannot restart modeld against a rail that
    # was cut during the ignition->offroad lag.
    if not chestnut_present:
      chestnut_powered = None
      chestnut_recovery_hold = False
    elif started and chestnut_powered is not True:
      # Power the rail before ensure_running() may start the onroad GPU owner.
      chestnut_power_attempt = time.monotonic()
      power_changed = set_pcie_power(True)
      if power_changed or started:
        # A failed power-on preflight must not block modeld's normal small-model
        # fallback: modeld performs its own link-up during initialization.
        chestnut_powered = True
      cloudlog.event("chestnut power", enabled=True, success=power_changed, error=not power_changed)
    elif not started and recovery_status in ("recovering", "usb3_retraining"):
      # ChestnutRecovery owns the rail for the duration of its repair. Do not
      # race its off->on cycle with an automatic offroad cut.
      pass
    elif not started and not chestnut_recovery_hold and chestnut_powered is not False and time.monotonic() - chestnut_power_attempt >= 5.:
      # Stop the GPU owner first so tinygrad can drain and finalize the device
      # before the downstream PCIe rails are removed. Either modeld variant may
      # hold it depending on the selected runner; stopping a dead process is a no-op.
      for name in ("modeld", "modeld_tinygrad"):
        managed_processes[name].stop()

      chestnut_power_attempt = time.monotonic()
      power_changed = set_pcie_power(False)
      if power_changed:
        chestnut_powered = False
      cloudlog.event("chestnut power", enabled=False, success=power_changed, error=not power_changed)

    # update offroad state for services that don't subscribe to deviceState
    if started != started_prev:
      params.put_bool("IsOffroad", not started, block=True)

    started_prev = started
    ignition_prev = ignition

    ensure_running(managed_processes.values(), started, params=params, CP=sm['carParams'], not_run=ignore)

    running = ' '.join("{}{}\u001b[0m".format("\u001b[32m" if p.proc.is_alive() else "\u001b[31m", p.name)
                       for p in managed_processes.values() if p.proc)
    print(running)
    cloudlog.debug(running)

    # send managerState
    msg = messaging.new_message('managerState', valid=True)
    msg.managerState.processes = [p.get_process_state_msg() for p in managed_processes.values()]
    pm.send('managerState', msg)

    # kick AGNOS power monitoring watchdog
    try:
      if sm.all_checks(['deviceState']):
        with atomic_write("/var/tmp/power_watchdog", "w", overwrite=True) as f:
          f.write(str(time.monotonic()))
    except Exception:
      pass

    # Exit main loop when uninstall/shutdown/reboot is needed
    shutdown = False
    for param in ("DoUninstall", "DoShutdown", "DoReboot"):
      if params.get_bool(param):
        shutdown = True
        params.put("LastManagerExitReason", f"{param} {datetime.datetime.now()}", block=True)
        cloudlog.warning(f"Shutting down manager - {param} set")

    if shutdown:
      break


def main() -> None:
  manager_init()
  if os.getenv("PREPAREONLY") is not None:
    return

  # SystemExit on sigterm
  signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(1))

  try:
    manager_thread()
  except Exception:
    traceback.print_exc()
    cloudlog.exception("crash")
  finally:
    manager_cleanup()

  params = Params()
  if params.get_bool("DoUninstall"):
    cloudlog.warning("uninstalling")
    HARDWARE.uninstall()
  elif params.get_bool("DoReboot"):
    cloudlog.warning("reboot")
    HARDWARE.reboot()
  elif params.get_bool("DoShutdown"):
    cloudlog.warning("shutdown")
    HARDWARE.shutdown()


if __name__ == "__main__":
  unblock_stdout()

  try:
    main()
  except KeyboardInterrupt:
    print("got CTRL-C, exiting")
  except Exception:
    add_file_handler(cloudlog)
    cloudlog.exception("Manager failed to start")

    try:
      managed_processes['ui'].stop()
    except Exception:
      pass

    # Show last 3 lines of traceback
    error = traceback.format_exc(-3)
    error = "Manager failed to start\n\n" + error
    with TextWindow(error) as t:
      t.wait_for_exit()

    raise

  # manual exit because we are forked
  sys.exit(0)
