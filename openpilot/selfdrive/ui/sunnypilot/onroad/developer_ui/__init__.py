"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from enum import IntEnum

import raylib_nb as rl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.sunnypilot.onroad.developer_ui.elements import (
  UiElement, RelDistElement, RelSpeedElement, SteeringAngleElement,
  DesiredLateralAccelElement, ActualLateralAccelElement, DesiredSteeringAngleElement,
  AEgoElement, LeadSpeedElement, FrictionCoefficientElement, LatAccelFactorElement,
  SteeringTorqueEpsElement, BearingDegElement, AltitudeElement, DesiredSteeringPIDElement,
  StorageElement, MemoryUsageElement, CpuTempMaxElement, EgpuElement,
  MemStorageElement, CpuSocElement, ModelStatsElement
)
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

BOTTOM_UI_FONT_SIZE = 38

_rotated_text_cache: dict[tuple[int, str, int], rl.RenderTexture] = {}


def draw_text_rotated(font: rl.Font, text: str, position: rl.Vector2, rotation: float, font_size: int, color: rl.Color) -> None:
  """Stand-in for rl.draw_text_pro, which raylib_nb doesn't bind: draw the text once into a cached
  texture, then draw that rotated about its top-left corner. Matches draw_text_pro (unscaled size)."""
  key = (font.texture.id, text, font_size)
  if key not in _rotated_text_cache:
    size = measure_text_cached(font, text, font_size)  # FONT_SCALE'd, so at least the unscaled text's size
    # drawing into a texture is slow on the CPU renderer, but this runs once per string
    rt = rl.load_render_texture(int(size.x) + 2, int(size.y) + 2)  # noqa: TID251
    rl.begin_texture_mode(rt)
    rl.clear_background(rl.BLANK)
    getattr(rl, "_orig_draw_text_ex", rl.draw_text_ex)(font, text, rl.Vector2(0, 0), font_size, 0, rl.WHITE)
    rl.end_texture_mode()
    rl.set_texture_filter(rt.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    _rotated_text_cache[key] = rt
  tex = _rotated_text_cache[key].texture
  # render textures are stored bottom-up: flip the source rect
  rl.draw_texture_pro(tex, rl.Rectangle(0, 0, tex.width, -tex.height), rl.Rectangle(position.x, position.y, tex.width, tex.height),
                      rl.Vector2(0, 0), rotation, color)


def get_bottom_dev_ui_offset():
  if ui_state.developer_ui in (DeveloperUiState.BOTTOM, DeveloperUiState.BOTH):
    return 64
  return 0


class DeveloperUiState(IntEnum):
  OFF = 0
  BOTTOM = 1
  RIGHT = 2
  BOTH = 3


class DeveloperUiRenderer(Widget):
  def __init__(self):
    super().__init__()
    self._font_bold: rl.Font = gui_app.font(FontWeight.BOLD)
    self._font_semi_bold: rl.Font = gui_app.font(FontWeight.SEMI_BOLD)
    self.dev_ui_mode = DeveloperUiState.OFF

    self.egpu_elem = EgpuElement()
    self.mem_storage_elem = MemStorageElement()
    self.cpu_soc_elem = CpuSocElement()
    self.model_stats_elem = ModelStatsElement()
    self.rel_dist_elem = RelDistElement()
    self.rel_speed_elem = RelSpeedElement()
    self.steering_angle_elem = SteeringAngleElement()
    self.desired_lat_accel_elem = DesiredLateralAccelElement()
    self.actual_lat_accel_elem = ActualLateralAccelElement()
    self.desired_steer_elem = DesiredSteeringAngleElement()
    self.desired_pid_steer_elem = DesiredSteeringPIDElement()
    self.a_ego_elem = AEgoElement()
    self.lead_speed_elem = LeadSpeedElement()
    self.friction_elem = FrictionCoefficientElement()
    self.storage_elem = StorageElement()
    self.memory_elem = MemoryUsageElement()
    self.lat_accel_factor_elem = LatAccelFactorElement()
    self.cpu_temp_max_elem = CpuTempMaxElement()
    self.steering_torque_elem = SteeringTorqueEpsElement()
    self.bearing_elem = BearingDegElement()
    self.altitude_elem = AltitudeElement()

  def _update_state(self) -> None:
    self.dev_ui_mode = ui_state.developer_ui

  def _render(self, rect: rl.Rectangle) -> None:
    if self.dev_ui_mode == DeveloperUiState.OFF:
      return

    if not ui_state.received_since_started("carState"):
      return

    if self.dev_ui_mode == DeveloperUiState.BOTTOM:
      self._draw_bottom_dev_ui(rect)
    elif self.dev_ui_mode == DeveloperUiState.RIGHT:
      self._draw_right_dev_ui(rect)
    elif self.dev_ui_mode == DeveloperUiState.BOTH:
      self._draw_right_dev_ui(rect)
      self._draw_bottom_dev_ui(rect)

  def _draw_right_dev_ui(self, rect: rl.Rectangle) -> None:
    sm = ui_state.sm
    controls_state = sm['controlsState']

    UI_BORDER_SIZE = 20
    container_width = 184
    x = int(rect.x + rect.width - container_width - UI_BORDER_SIZE * 2)
    y = int(rect.y + UI_BORDER_SIZE * 1.5)

    elements = [
      self.rel_dist_elem.update(sm, ui_state.is_metric),
      self.rel_speed_elem.update(sm, ui_state.is_metric),
      self.steering_angle_elem.update(sm, ui_state.is_metric),
    ]
    if controls_state.lateralControlState.which() == 'torqueState':
      elements.append(self.desired_lat_accel_elem.update(sm, ui_state.is_metric))
    elif controls_state.lateralControlState.which() == 'angleState':
      elements.append(self.desired_steer_elem.update(sm, ui_state.is_metric))
    elif controls_state.lateralControlState.which() == 'pidState':
      elements.append(self.desired_pid_steer_elem.update(sm, ui_state.is_metric))

    elements.append(self.actual_lat_accel_elem.update(sm, ui_state.is_metric))

    current_y = y
    for element in elements:
      current_y += self._draw_right_dev_ui_element(x, current_y, element)

  def _draw_right_dev_ui_element(self, x: int, y: int, element: UiElement) -> int:
    x += 0
    y += 230
    container_width = 184
    label_size = 28
    value_size = 60
    unit_size = 28
    label_width = measure_text_cached(self._font_bold, element.label, label_size, 0).x
    centered_label_x = x + (container_width - label_width) / 2
    rl.draw_text_ex(self._font_bold, element.label, rl.Vector2(centered_label_x, y), label_size, 0, rl.WHITE)

    y += 45
    value_width = measure_text_cached(self._font_bold, element.value, value_size, 0).x
    centered_value_x = x + (container_width - value_width) / 2
    rl.draw_text_ex(self._font_bold, element.value, rl.Vector2(centered_value_x, y), value_size, 0, element.color)

    if element.unit:
      units_height = measure_text_cached(self._font_bold, element.unit, unit_size, 0).x

      units_x = x + container_width
      units_y = y + (value_size / 2) + (units_height / 2)

      draw_text_rotated(self._font_bold, element.unit, rl.Vector2(units_x, units_y), -90.0, unit_size, rl.WHITE)

    return 130

  def _draw_bottom_dev_ui(self, rect: rl.Rectangle) -> None:
    sm = ui_state.sm

    elements = [
      # 4 groups: model+eGPU telemetry | CPU temp+SoC load | RAM temp/usage+disk | GPS altitude
      self.egpu_elem.update(sm, ui_state.chestnut_state),
      self.cpu_soc_elem.update(sm, ui_state.is_metric),
      self.mem_storage_elem.update(sm, ui_state.is_metric),
      self.altitude_elem.update(sm, ui_state.is_metric),
    ]

    if not elements:
      return

    # single row at the requested 38 px (shrinks only if the content would overflow)
    margin = 12
    min_gap = 8
    n = len(elements)
    available = rect.width - 2 * margin - (n + 1) * min_gap
    font_size = BOTTOM_UI_FONT_SIZE
    widths = []
    while font_size > 16:
      widths = []
      for element in elements:
        element.measure(self._font_bold, font_size)
        widths.append(element.total_width)
      if sum(widths) <= available:
        break
      font_size -= 1

    bar_height = int(font_size * 1.55)
    y = int(rect.y + rect.height - bar_height)
    rl.draw_rectangle(int(rect.x), y, int(rect.width), bar_height, rl.Color(0, 0, 0, 150))

    total = sum(widths)
    gap_width = max(min_gap, (rect.width - 2 * margin - total) / (n + 1))
    center_y = y + bar_height / 2
    current_x = rect.x + margin + gap_width
    for i, element in enumerate(elements):
      element_center_x = int(current_x + widths[i] / 2)
      self._draw_bottom_dev_ui_element(element_center_x, center_y, element, font_size)
      current_x += widths[i] + gap_width

  def _draw_bottom_dev_ui_element(self, center_x: int, y: int, element: UiElement, font_size: int) -> None:
    start_x = center_x - element.total_width / 2

    rl.draw_text_ex(self._font_bold, element.label_text, rl.Vector2(start_x, y - font_size // 2), font_size, 0, rl.WHITE)
    value_x = start_x + element.label_width
    if element.value_parts is None:
      rl.draw_text_ex(self._font_bold, element.val_text, rl.Vector2(value_x, y - font_size // 2), font_size, 0, element.color)
    else:
      for text, color in element.value_parts:
        rl.draw_text_ex(self._font_bold, text, rl.Vector2(value_x, y - font_size // 2), font_size, 0, color)
        value_x += measure_text_cached(self._font_bold, text, font_size, 0).x

    if element.unit:
      rl.draw_text_ex(self._font_bold, element.unit_text, rl.Vector2(start_x + element.label_width + element.val_width, y - font_size // 2),
                      font_size, 0, rl.WHITE)
