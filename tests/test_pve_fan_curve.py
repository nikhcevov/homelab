from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest

import yaml
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "roles/pve_fans/files/pve-fan-control.py"

_SPEC = importlib.util.spec_from_file_location("pve_fan_control", SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
fan = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = fan
_SPEC.loader.exec_module(fan)


class CurveTest(unittest.TestCase):
    def test_clamps_below_and_above(self) -> None:
        curve = fan.Curve(((38.0, 50.0), (42.0, 65.0), (48.0, 100.0)))
        self.assertEqual(curve.duty(20), 50.0)
        self.assertEqual(curve.duty(38), 50.0)
        self.assertEqual(curve.duty(60), 100.0)

    def test_interpolates_between_points(self) -> None:
        curve = fan.Curve(((40.0, 50.0), (44.0, 90.0)))
        self.assertEqual(curve.duty(42), 70.0)

    def test_rejects_empty_curve(self) -> None:
        with self.assertRaises(fan.FanControlError):
            fan.validate_curve([], "curve")

    def test_rejects_non_ascending_temperatures(self) -> None:
        with self.assertRaises(fan.FanControlError):
            fan.validate_curve([[40, 50], [40, 60]], "curve")

    def test_rejects_out_of_range_percent(self) -> None:
        with self.assertRaises(fan.FanControlError):
            fan.validate_curve([[40, 50], [42, 101]], "curve")


class ChooseDutyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.disk_curve = fan.Curve(((38.0, 50.0), (42.0, 65.0), (48.0, 100.0)))
        self.cpu_curve = fan.Curve(((60.0, 50.0), (80.0, 80.0), (85.0, 100.0)))
        self.fallback_curve = fan.Curve(((35.0, 50.0), (50.0, 100.0)))

    def duty(self, disk, cpu, fallback=None) -> int:
        return fan.choose_duty(
            disk,
            cpu,
            fallback,
            self.disk_curve,
            self.cpu_curve,
            self.fallback_curve,
            minimum=50,
            maximum=100,
        )

    def test_disk_curve_wins_when_hotter(self) -> None:
        self.assertEqual(self.duty(42, 55), 65)

    def test_cpu_curve_wins_when_disk_is_cool(self) -> None:
        self.assertEqual(self.duty(38, 80), 80)

    def test_minimum_is_enforced(self) -> None:
        self.assertEqual(self.duty(30, 40), 50)

    def test_fallback_used_without_disk_or_cpu(self) -> None:
        self.assertEqual(self.duty(None, None, 45), 83)

    def test_missing_sources_fail_closed(self) -> None:
        with self.assertRaises(fan.FanControlError):
            self.duty(None, None, None)


class SmartctlParseTest(unittest.TestCase):
    def _fake_smartctl(self, directory: str, body: str) -> str:
        path = Path(directory) / "smartctl"
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def test_reads_temperature_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = self._fake_smartctl(
                directory,
                'printf \'%s\' \'{"temperature":{"current":41}}\'\nexit 0\n',
            )
            temperatures = fan.read_disk_temperatures(["/dev/sdz"], executable, 5)
        self.assertEqual(temperatures, {"sdz": 41.0})

    def test_skips_standby_disk(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = self._fake_smartctl(directory, "exit 2\n")
            temperatures = fan.read_disk_temperatures(["/dev/sdz"], executable, 5)
        self.assertEqual(temperatures, {})

    def test_skips_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = self._fake_smartctl(directory, "printf 'not json'\nexit 0\n")
            temperatures = fan.read_disk_temperatures(["/dev/sdz"], executable, 5)
        self.assertEqual(temperatures, {})


class ZoneDutyTest(unittest.TestCase):
    def test_parses_hex_duty(self) -> None:
        original = fan.ipmi
        fan.ipmi = lambda *args, **kwargs: " 41"
        try:
            self.assertEqual(fan.read_zone_duty(0), 65)
        finally:
            fan.ipmi = original

    def test_rejects_invalid_duty_output(self) -> None:
        original = fan.ipmi
        fan.ipmi = lambda *args, **kwargs: "not-a-duty"
        try:
            with self.assertRaises(fan.FanControlError):
                fan.read_zone_duty(0)
        finally:
            fan.ipmi = original


class SettingsTest(unittest.TestCase):
    def _payload(self) -> dict:
        return {
            "zone": 0,
            "poll_seconds": 120,
            "smartctl_path": "/usr/sbin/smartctl",
            "smartctl_timeout_seconds": 30,
            "disks": ["/dev/sdz"],
            "disk_curve": [[38, 50], [42, 65], [48, 100]],
            "cpu_curve": [[60, 50], [85, 100]],
            "fallback_curve": [[35, 50], [50, 100]],
            "min_percent": 50,
            "max_percent": 100,
            "fail_safe_percent": 100,
            "textfile_path": "/var/lib/node_exporter/textfile/pve_fans.prom",
        }

    def test_loads_valid_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps(self._payload()), encoding="utf-8")
            settings = fan.load_settings(path)
        self.assertEqual(settings.zone, 0)
        self.assertEqual(settings.disk_curve.duty(42), 65)

    def test_rejects_unknown_zone(self) -> None:
        payload = self._payload()
        payload["zone"] = 2
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(fan.FanControlError):
                fan.load_settings(path)

    def test_metrics_are_written(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pve_fans.prom"
            fan.write_metrics(path, 65, {"sde": 45.0}, 58.0, 1000.0, 2)
            content = path.read_text(encoding="utf-8")
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertIn("pve_fan_duty_percent 65", content)
        self.assertIn("pve_fan_max_hdd_celsius 45.0", content)
        self.assertIn('pve_fan_disk_celsius{device="sde"} 45.0', content)
        self.assertIn("pve_fan_controller_errors_total 2", content)


class RoleTemplateTest(unittest.TestCase):
    def test_rendered_configuration_validates(self) -> None:
        defaults = yaml.safe_load(
            (ROOT / "roles/pve_fans/defaults/main.yml").read_text(encoding="utf-8")
        )
        environment = Environment()
        environment.filters["to_nice_json"] = lambda value: json.dumps(
            value, indent=4, sort_keys=True
        )
        rendered = environment.from_string(
            (ROOT / "roles/pve_fans/templates/config.json.j2").read_text(encoding="utf-8")
        ).render(**defaults)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(rendered, encoding="utf-8")
            settings = fan.load_settings(path)

        self.assertEqual(settings.zone, 0)
        self.assertEqual(settings.disk_curve.duty(42), 65)
        self.assertEqual(settings.disks[0], defaults["pve_fans_disks"][0])
        self.assertEqual(settings.textfile_path.name, "pve_fans.prom")


if __name__ == "__main__":
    unittest.main()
