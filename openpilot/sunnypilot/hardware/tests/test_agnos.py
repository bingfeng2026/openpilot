import json
import os
from pathlib import Path
import subprocess

import pytest

from openpilot.sunnypilot.hardware.agnos import UnsafeBootChainManifest, validate_agnos_manifest
from openpilot.sunnypilot.hardware.profile import HardwareProfile


REPO_ROOT = Path(__file__).parents[4]
STANDARD_MANIFEST = Path(__file__).parents[3] / "common/hardware/comma/agnos.json"
C3XL_MANIFEST = Path(__file__).parents[3] / "common/hardware/comma/agnos-c3xl.json"


def read_manifest(path: Path = C3XL_MANIFEST) -> list[dict]:
  with path.open() as manifest_file:
    return json.load(manifest_file)


def test_c3xl_manifest_matches_allowlist() -> None:
  validate_agnos_manifest(read_manifest(), HardwareProfile.C3XL)


@pytest.mark.parametrize("name", ["xbl", "xbl_config", "abl", "aop", "devcfg", "boot"])
def test_c3xl_rejects_changed_boot_chain_image(name: str) -> None:
  manifest = read_manifest()
  partition = next(partition for partition in manifest if partition["name"] == name)
  partition["hash"] = "0" * 64

  with pytest.raises(UnsafeBootChainManifest, match=name):
    validate_agnos_manifest(manifest, HardwareProfile.C3XL)


def test_standard_profile_does_not_apply_c3xl_allowlist() -> None:
  manifest = read_manifest(STANDARD_MANIFEST)
  next(partition for partition in manifest if partition["name"] == "boot")["hash"] = "0" * 64
  validate_agnos_manifest(manifest, HardwareProfile.STANDARD)


def test_standard_manifest_is_official_agnos_20_8() -> None:
  partitions = {partition["name"]: partition for partition in read_manifest(STANDARD_MANIFEST)}
  assert set(partitions) == {"xbl", "xbl_config", "abl", "aop", "devcfg", "boot", "system"}
  assert partitions["boot"]["hash"] == "ed2103b051c8e26ad85f8ab0547a480e5bdf77020f75331924b2fbbbd19b7d5e"
  assert partitions["system"]["hash_raw"] == "035b1f5a8fe1c41a0c4eecaaa06b8f0c131618620c65babe250af04aabf4f011"


def test_c3xl_manifest_uses_official_20_8_system_with_validated_boot_chain() -> None:
  partitions = {partition["name"]: partition for partition in read_manifest(C3XL_MANIFEST)}
  assert partitions["boot"]["hash"] == "08a5e265076d5812bfb260fef02d0695aadb117bd4f74258497aab9fd80ea012"
  assert partitions["system"]["hash_raw"] == "035b1f5a8fe1c41a0c4eecaaa06b8f0c131618620c65babe250af04aabf4f011"


@pytest.mark.parametrize("profile,version,manifest", [
  ("standard", "20.8-sunnypilot.1", "openpilot/common/hardware/comma/agnos.json"),
  ("c3xl", "20.8-sunnypilot.1", "openpilot/common/hardware/comma/agnos-c3xl.json"),
])
def test_launch_environment_selects_profile_specific_agnos(profile: str, version: str, manifest: str) -> None:
  env = os.environ.copy()
  env["SUNNYPILOT_HARDWARE_PROFILE"] = profile
  output = subprocess.check_output(
    ["bash", "-c", "unset AGNOS_VERSION AGNOS_MANIFEST_FILE; source launch_env.sh; printf '%s\\n%s\\n' \"$AGNOS_VERSION\" \"$AGNOS_MANIFEST_FILE\""],
    cwd=REPO_ROOT, env=env, text=True,
  ).splitlines()
  assert output == [version, manifest]
  # Exercise the path the launcher really uses, not just its string value.
  selected = REPO_ROOT / output[1]
  assert selected.is_file(), f"Selected boot manifest is missing: {selected}"
  validate_agnos_manifest(read_manifest(selected), HardwareProfile(profile))


def test_updater_reads_real_shell_configuration_and_skips_installed_os(monkeypatch):
  from openpilot.system.updated import updated
  from openpilot.common.hardware.comma import agnos
  monkeypatch.setenv('SUNNYPILOT_HARDWARE_PROFILE', 'c3xl')
  monkeypatch.setattr(updated, 'OVERLAY_MERGED', str(REPO_ROOT))
  monkeypatch.setattr(updated.HARDWARE, 'get_os_version', lambda: '20.8-sunnypilot.1')
  monkeypatch.setattr(agnos, 'flash_agnos_update', lambda *a: pytest.fail('Must not flash an already installed OS'))
  updated.handle_agnos_update()


def test_fresh_install_upgrade_passes_existing_validated_manifest(monkeypatch):
  from openpilot.system.updated import updated
  from openpilot.common.hardware.comma import agnos
  monkeypatch.setenv('SUNNYPILOT_HARDWARE_PROFILE', 'c3xl')
  monkeypatch.setattr(updated, 'OVERLAY_MERGED', str(REPO_ROOT))
  monkeypatch.setattr(updated.HARDWARE, 'get_os_version', lambda: '18.4')
  monkeypatch.setattr(updated, 'set_consistent_flag', lambda value: None)
  monkeypatch.setattr(agnos, 'get_target_slot_number', lambda: 1)
  flashed = []
  def validate_only(path, slot, log):
    validate_agnos_manifest(read_manifest(Path(path)), HardwareProfile.C3XL)
    flashed.append((Path(path), slot))
  monkeypatch.setattr(agnos, 'flash_agnos_update', validate_only)
  updated.handle_agnos_update()
  assert flashed == [(C3XL_MANIFEST, 1)]


@pytest.mark.parametrize('model_name,manifest', [
  ('comma tici', STANDARD_MANIFEST.with_name('agnos-c3.json')), ('comma tizi', STANDARD_MANIFEST),
])
def test_factory_reset_without_profile_file_uses_device_model(tmp_path, model_name, manifest):
  model = tmp_path / 'model'
  model.write_bytes(model_name.encode() + b'\x00')
  env = os.environ.copy()
  env.pop('SUNNYPILOT_HARDWARE_PROFILE', None)
  env['SUNNYPILOT_HARDWARE_PROFILE_FILE'] = str(tmp_path / 'absent-profile')
  env['SUNNYPILOT_HARDWARE_MODEL_FILE'] = str(model)
  selected = subprocess.check_output(['bash', '-c',
    'unset AGNOS_VERSION AGNOS_MANIFEST_FILE; source launch_env.sh; printf "%s" "$AGNOS_MANIFEST_FILE"'],
    cwd=REPO_ROOT, env=env, text=True)
  assert REPO_ROOT / selected == manifest
  assert (REPO_ROOT / selected).is_file()
