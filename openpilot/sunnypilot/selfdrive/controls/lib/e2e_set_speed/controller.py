"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Set Speed Assist for experimental mode (adapted from zoompilot / 83066 c4op).

The driving model has no set-speed input and keeps its own following distance. With no lead it
cruises under the set speed, and behind a lead it follows further back. This lifts the e2e
candidate toward what chill mode would do and never lowers it:

  e2e = a_model + lift,  lift -> gain * fade * max(0, floor - a_model)

floor is chill mode's answer, the lower of the planner's own lead MPC and cruise candidates,
capped at the approach pace (approach.py). A lead that brakes binds through the MPC candidate at
once; every slowdown is the model's.
"""
import math
from enum import IntEnum

import numpy as np

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.controls.lib.tesla_custom_config import (
  CONFIG_PATH as CUSTOM_CONFIG_PATH,
  LOW_SPEED_FOLLOW_PROFILES,
  get_e2e_set_speed_enabled,
  load_config as load_custom_config,
)
from openpilot.sunnypilot import PARAMS_UPDATE_PERIOD


class Inhibit(IntEnum):
  disabled = 0
  inactive = 1
  invalid = 2
  laneChange = 3
  none = 4


LaneChangeState = log.LaneChangeState

# Lowered from 5.0..8.0 m/s to 2.5..5.5 m/s (9..20 kph) for brisker urban stop-and-go following;
# MPC lead braking and a_model < -0.3 / planned_slowdown still drop gain to 0 immediately.
MIN_SPEED = 2.5  # m/s
FULL_SPEED = 5.5  # m/s

GAIN_BP = [-0.3, -0.1]  # m/s^2
FADE_LAT_BP = [0.6, 1.0]  # m/s^2
HORIZON = 10.0  # s
LEAD_TTC_BP = [15., 25.]  # s

RISE_JERK = 0.2  # m/s^3
LIFT_FALL = 2.4  # m/s^3
FADE_JERK = 0.3  # m/s^3
MIN_GAP = 0.05  # m/s^2

T_IDXS = np.asarray(ModelConstants.T_IDXS)
HORIZON_MASK = T_IDXS <= HORIZON


def planned_slowdown(v_ego: float, plan_v: np.ndarray, lead) -> float:
  """m/s the car is set to shed over the horizon: down to the plan's lowest speed, or a closing
  lead's closing speed as it nears contact."""
  drop = v_ego - float(np.min(plan_v[HORIZON_MASK]))
  if lead.present and math.isfinite(lead.vRel) and math.isfinite(lead.dRel) and lead.vRel < 0.:
    ttc = max(lead.dRel, 0.) / -lead.vRel
    drop = max(drop, -lead.vRel * float(np.interp(ttc, LEAD_TTC_BP, [1., 0.])))
  return drop


class E2ESetSpeedController:
  def __init__(self, dt: float = DT_MDL, config_path: str = CUSTOM_CONFIG_PATH):
    self.dt = dt
    self.config_path = config_path
    self.params_frames = int(PARAMS_UPDATE_PERIOD / dt)
    self.frame = -1
    self.enabled = False
    self.min_speed = MIN_SPEED
    self.full_speed = FULL_SPEED
    self._reset(Inhibit.disabled)

  def _reset(self, reason) -> None:
    self.gain = 0.
    self.fade = 0.
    self.plan_fade = 0.
    self.floor = 0.
    self.lift = 0.
    self.e2e = -math.inf
    self.inhibit = reason

  def _update_params(self) -> None:
    if self.frame % self.params_frames == 0:
      self.enabled = get_e2e_set_speed_enabled()
      prof = LOW_SPEED_FOLLOW_PROFILES[load_custom_config(self.config_path)["follow_level"]]
      self.min_speed = prof["min_speed"]
      self.full_speed = prof["full_speed"]

  def update(self, sm: messaging.SubMaster, a_model: float, a_chill: float, is_e2e: bool, reset_state: bool,
             steer_lat_accel: float = 0.) -> float:
    """Return the e2e candidate; a_model unchanged whenever the feature is off or idle."""
    self.frame += 1
    self._update_params()

    if not self.enabled and self.lift == 0.:
      self._reset(Inhibit.disabled)
      return a_model
    if not is_e2e or reset_state:
      self._reset(Inhibit.inactive)
      return a_model

    md = sm['modelV2']
    v_ego = sm['carState'].vEgo
    vel = np.asarray(md.velocity.x, dtype=float)
    yaw_rate = np.asarray(md.orientationRate.z, dtype=float)
    if (len(vel) != ModelConstants.IDX_N or len(yaw_rate) != ModelConstants.IDX_N or
        not (np.isfinite(vel).all() and np.isfinite(yaw_rate).all()) or
        not all(math.isfinite(x) for x in (v_ego, a_model, a_chill, steer_lat_accel))):
      self._reset(Inhibit.invalid)
      return a_model

    kappa_ahead = float(np.max((np.abs(yaw_rate) / np.maximum(vel, 1.))[HORIZON_MASK]))
    lat_ahead = max(abs(steer_lat_accel), kappa_ahead * v_ego ** 2)

    self.floor = a_chill
    self.plan_fade = float(np.interp(-planned_slowdown(v_ego, vel, sm['radarState'].leadOne) / HORIZON, GAIN_BP, [0., 1.]))
    self.gain = (min(float(np.interp(a_model, GAIN_BP, [0., 1.])), self.plan_fade) *
                 float(np.interp(v_ego, [self.min_speed, self.full_speed], [0., 1.])))
    gap = max(0., self.floor - a_model)
    fade = float(np.interp(lat_ahead, FADE_LAT_BP, [1., 0.]))
    self.fade = max(fade, self.fade - FADE_JERK * self.dt / max(gap, MIN_GAP))

    if not self.enabled:
      self.inhibit = Inhibit.disabled
    elif md.meta.laneChangeState != LaneChangeState.off:
      self.inhibit = Inhibit.laneChange
    else:
      self.inhibit = Inhibit.none
    target = self.gain * self.fade * gap if self.inhibit == Inhibit.none else 0.
    rise = max(self.e2e + RISE_JERK * self.dt - a_model, 0.)
    fall = max(LIFT_FALL * self.dt, (1. - self.gain) * self.lift)
    self.lift = max(min(target, rise), self.lift - fall)
    self.e2e = a_model + self.lift
    return self.e2e
