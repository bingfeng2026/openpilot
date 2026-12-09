#!/usr/bin/env python3
import numpy as np

import openpilot.cereal.messaging as messaging
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.selfdrive.controls.lib.curve_speed import CurveSpeed
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalMpc, LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N, get_accel_from_plan, should_stop, smooth_value
from openpilot.selfdrive.controls.lib.tesla_custom_config import GAS_COAST_PROFILES, load_config as load_custom_config
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET
from openpilot.common.swaglog import cloudlog

from openpilot.sunnypilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlannerSP
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_set_speed.approach import approach_accel
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_set_speed.controller import E2ESetSpeedController

J_CRUISE_VALS = [1.6, 1.2, 0.8, 0.6]
J_CRUISE_BP = [0., 10.0, 25., 40.]
A_CRUISE_MIN = -0.5
# Smooth Tesla-EAP-style coasting back to set speed after gas pedal override release
A_GAS_COAST_MIN = -0.20      # m/s^2 (~-0.72 kph/s), natural EV coasting instead of active -0.50 regen
J_GAS_COAST_DECEL = 0.25     # m/s^3, gentle onset of coasting deceleration
GAS_COAST_TAU = 2.0          # s, smooth taper as speed converges to v_cruise
A_FORCE_DECEL_MIN = -1.2  # unresponsive driver, soft disable
CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]


def get_cruise_accel(v_cruise, v_ego, a_cruise_prev, a_target_prev, dt, a_min=A_CRUISE_MIN, gas_coast=False, coast_profile=None):
  j_cruise = np.interp(v_ego, J_CRUISE_BP, J_CRUISE_VALS)
  if gas_coast and v_ego > v_cruise:
    a_coast_min = coast_profile["a_min"] if coast_profile else A_GAS_COAST_MIN
    j_coast_decel = coast_profile["j_decel"] if coast_profile else J_GAS_COAST_DECEL
    coast_tau = coast_profile["tau"] if coast_profile else GAS_COAST_TAU
    target_accel = smooth_value(v_cruise - v_ego, min(a_cruise_prev, 0.0), tau=coast_tau, dt=dt)
    target_accel = np.clip(target_accel, a_coast_min, 0.0)
    if a_cruise_prev > 0.0:
      # Release positive accel promptly on gas lift without overshooting into braking
      a_low = max(a_cruise_prev - 2.0 * j_cruise * dt, -j_coast_decel * dt)
    else:
      a_low = min(a_cruise_prev, a_target_prev) - j_coast_decel * dt
    return float(np.clip(target_accel, a_low, a_cruise_prev + j_cruise * dt))

  target_accel = np.clip(v_cruise - v_ego, a_min, ACCEL_MAX)
  target_accel = float(np.clip(target_accel, min(a_cruise_prev, a_target_prev) - j_cruise * dt, a_cruise_prev + j_cruise * dt))

  return target_accel

  return target_accel


class LongitudinalPlanner(LongitudinalPlannerSP):
  def __init__(self, CP, CP_SP, init_v=0.0, init_a=0.0, dt=DT_MDL):
    self.CP = CP
    self.mpc = LongitudinalMpc(dt=dt)
    LongitudinalPlannerSP.__init__(self, self.CP, CP_SP, self.mpc)
    self.fcw = False
    self.dt = dt
    self.accel_boost = AccelBoost()
    self.curve_speed = CurveSpeed(dt)
    self.e2e_set_speed = E2ESetSpeedController(dt=self.dt)

    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, self.dt)
    self.a_cruise = init_a
    self.output_a_target = init_a
    self.output_should_stop = False
    self._is_tesla = CP.brand == "tesla"
    self.gas_pressed_while_engaged = False
    self.gas_coast_active = False
    self.gas_coast_v_cruise = 0.0
    self.coast_profile = GAS_COAST_PROFILES[1]
    self._custom_cfg_frame = 0

    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)

  def update(self, sm):
    LongitudinalPlannerSP.update(self, sm)

    v_ego = sm['carState'].vEgo
    personality = sm['selfdriveState'].personality
    v_cruise_kph = min(sm['carState'].vCruise, V_CRUISE_MAX)
    v_cruise = v_cruise_kph * CV.KPH_TO_MS
    a_cruise_min = A_CRUISE_MIN
    if sm['controlsState'].forceDecel:
      v_cruise = 0.0
      a_cruise_min = A_FORCE_DECEL_MIN

    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off

    # Reset current state when not engaged, or user is controlling the speed
    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['selfdriveState'].enabled
    # PCM cruise speed may be updated a few cycles later, check if initialized
    v_cruise_initialized = sm['carState'].vCruise != V_CRUISE_UNSET
    reset_state = reset_state or not v_cruise_initialized

    if reset_state:
      self.v_desired_filter.x = v_ego
      self.output_a_target = np.clip(sm['carState'].aEgo, ACCEL_MIN, ACCEL_MAX)
      self.a_cruise = self.output_a_target
      self.curve_speed.reset()

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))

    # No change cost when user is controlling the speed, or when standstill
    prev_accel_constraint = not (reset_state or sm['carState'].standstill)

    # Get new v_cruise and a_target from Smart Cruise Control and Speed Limit Assist
    prev_output_a_target = self.output_a_target  # the cruise law's lower bound, before update_targets reseeds it
    v_cruise, self.output_a_target = LongitudinalPlannerSP.update_targets(self, sm, self.v_desired_filter.x, self.output_a_target, v_cruise)

    self.mpc.set_weights(prev_accel_constraint, personality=personality)
    if self.CP.openpilotLongitudinalControl:
      self.mpc.set_cur_state(self.v_desired_filter.x, self.output_a_target)
      self.mpc.update(sm['modelV2'], sm['radarState'], personality=personality)
    else:
      self.mpc.set_cur_state(v_ego, sm['carState'].aEgo)
      self.mpc.update(None, sm['radarState'], personality=personality)

    self.v_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.a_solution)
    self.j_desired_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_MPC[:-1], self.mpc.j_solution)

    # TODO counter is only needed because radar is glitchy, remove once radar is gone
    self.fcw = self.mpc.crash_cnt > 2 and not sm['carState'].standstill
    if self.fcw:
      cloudlog.info("FCW triggered")

    # Save starting point for next iteration
    a_prev = self.output_a_target

    action_t =  self.CP.longitudinalActuatorDelay + DT_MDL
    output_a_target_mpc = get_accel_from_plan(self.v_desired_trajectory, self.a_desired_trajectory, CONTROL_N_T_IDX,
                                              action_t=action_t)
    output_should_stop_mpc = should_stop(v_ego, output_a_target_mpc)
    if self.scc.vision.enabled and self.CP.openpilotLongitudinalControl:
      self.curve_speed.reset()
      curve_offset = 0.0
    else:
      curve_offset = self.curve_speed.update(sm['modelV2'], sm['vehicleParameters'].roll)
    output_a_target_e2e = sm['modelV2'].action.desiredAcceleration + curve_offset
    output_should_stop_e2e = sm['modelV2'].action.shouldStop

    # Smooth Tesla-EAP-style coasting (Scheme B): after releasing the accelerator above the
    # unchanged cruise set speed, coast gently back to it. Exit on gas again, brake, disengage,
    # a manual set-speed drop, SCC/SLA taking over, or once the speed is back at the set speed.
    engaged = sm['selfdriveState'].enabled and not sm['controlsState'].forceDecel and not sm['carState'].brakePressed
    if not self._is_tesla or not engaged or not v_cruise_initialized:
      self.gas_pressed_while_engaged = False
      self.gas_coast_active = False
    elif sm['carState'].gasPressed:
      self.gas_pressed_while_engaged = True
      self.gas_coast_active = False
    else:
      if self.gas_pressed_while_engaged:
        self.gas_pressed_while_engaged = False
        if v_ego > v_cruise + 0.3 and self.source == LongitudinalPlanSource.cruise:
          self.gas_coast_active = True
          self.gas_coast_v_cruise = v_cruise
      if self.gas_coast_active:
        if (v_ego <= v_cruise + 0.15 or v_cruise < self.gas_coast_v_cruise - 0.2 or
            self.source != LongitudinalPlanSource.cruise):
          self.gas_coast_active = False
        elif v_cruise > self.gas_coast_v_cruise:
          self.gas_coast_v_cruise = v_cruise

    if self._custom_cfg_frame % max(1, int(round(1.0 / self.dt))) == 0:
      self.coast_profile = GAS_COAST_PROFILES[load_custom_config()["coast_level"]]
    self._custom_cfg_frame += 1

    self.a_cruise = get_cruise_accel(v_cruise, self.v_desired_filter.x, self.a_cruise, prev_output_a_target, self.dt, a_min=a_cruise_min, gas_coast=self.gas_coast_active, coast_profile=self.coast_profile)
    cruise_should_stop = should_stop(v_ego, self.a_cruise)

    steer_lat_accel = sm['controlsState'].curvature * v_ego ** 2
    a_chill = min(output_a_target_mpc, self.a_cruise,
                  approach_accel(v_ego, self.output_v_target, personality))
    output_a_target_e2e = self.e2e_set_speed.update(sm, output_a_target_e2e, a_chill,
                                                    self.CP.openpilotLongitudinalControl,
                                                    reset_state, steer_lat_accel)
    if not self.e2e_set_speed.enabled:
      boosted = self.accel_boost.update(sm, output_a_target_e2e, output_a_target_mpc, self.a_cruise)
      if curve_offset == 0.0:
        output_a_target_e2e = boosted

    candidates = [(output_a_target_mpc, self.mpc.source, output_should_stop_mpc),
                  (self.a_cruise, LongitudinalPlanSource.cruise, cruise_should_stop),
                  (output_a_target_e2e, LongitudinalPlanSource.e2e, output_should_stop_e2e)]

    output_a_target, self.mpc.source, _ = min(candidates, key=lambda c: c[0])
    self.output_should_stop = self.stop_hold.update(any(should_stop for _, _, should_stop in candidates), active=sm['carControl'].longActive)
    self.output_a_target = np.clip(output_a_target, ACCEL_MIN, ACCEL_MAX)

    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.output_a_target + a_prev) / 2.0

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    plan_send.valid = sm.all_checks()

    longitudinalPlan = plan_send.longitudinalPlan
    longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    longitudinalPlan.processingDelay = (plan_send.logMonoTime - sm.logMonoTime['modelV2']) / 1e9
    longitudinalPlan.solverExecutionTime = self.mpc.solve_time

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.present or sm['radarState'].leadTwo.present
    longitudinalPlan.longitudinalPlanSource = self.mpc.source
    longitudinalPlan.fcw = self.fcw

    longitudinalPlan.aTarget = float(self.output_a_target)
    longitudinalPlan.accelBoost = float(self.accel_boost.total_boost)
    longitudinalPlan.shouldStop = bool(self.output_should_stop)
    longitudinalPlan.allowBrake = True

    pm.send('longitudinalPlan', plan_send)

    self.publish_longitudinal_plan_sp(sm, pm)
