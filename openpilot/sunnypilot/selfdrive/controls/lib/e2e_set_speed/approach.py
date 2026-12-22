"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Set Speed Assist's approach pace: how hard the lift may pull toward the target speed, by speed and
personality. Its own module so the UI can read the ceiling without importing the controller.
"""
import math

import numpy as np

from openpilot.cereal import log

APPROACH_BP = [0., 4., 9., 14., 18., 25.]  # m/s
APPROACH_V = [1.5, 1.75, 1.45, 1.05, 0.85, 0.65]  # m/s^2
APPROACH_JERK_BP = [8., 14.]  # m/s
APPROACH_JERK_V = [0.1, 0.035]  # m/s^3
APPROACH_PERSONALITY_OFFSET = {
  log.LongitudinalPersonality.relaxed: -0.15,
  log.LongitudinalPersonality.standard: 0.,
  log.LongitudinalPersonality.aggressive: 0.15,
}  # m/s^2


def approach_ceiling(v_ego: float, personality: int) -> float:
  """The most the floor asks for at v_ego, a long way under the target."""
  return float(np.interp(v_ego, APPROACH_BP, APPROACH_V) + APPROACH_PERSONALITY_OFFSET[personality])


def approach_accel(v_ego: float, v_target: float, personality: int) -> float:
  """Max floor accel while closing on v_target; the (negative) gap at or above it."""
  gap = v_target - v_ego
  jerk = float(np.interp(v_ego, APPROACH_JERK_BP, APPROACH_JERK_V))
  return min(math.sqrt(2. * jerk * max(gap, 0.)), gap, approach_ceiling(v_ego, personality))
