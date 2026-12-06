#!/usr/bin/env python3
"""PVE IPMI fan control for Supermicro mainboards.

The daemon keeps the BMC in FULL mode and drives one IPMI fan zone from the
hottest readable SATA/SAS disk and the CPU package temperature. Standby disks
are skipped, so the existing HDD standby policy is not disturbed. Stopping the
service restores the BMC's Optimal (automatic) mode.
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

CONFIG_PATH = Path("/etc/pve-fans/config.json")
IPMITOOL = "/usr/bin/ipmitool"

# Supermicro OEM fan commands (X10-X13/H10-H13).
RAW_FAN_MODE_GET = ("raw", "0x30", "0x45", "0x00")
RAW_FAN_MODE_SET = ("raw", "0x30", "0x45", "0x01")
RAW_ZONE_GET = ("raw", "0x30", "0x70", "0x66", "0x00")
RAW_ZONE_SET = ("raw", "0x30", "0x70", "0x66", "0x01")

MODE_FULL = "01"
MODE_OPTIMAL = "02"

# Apply decreases only when they are at least this large. Increases are always
# applied immediately so a rising temperature is never delayed.
DECREASE_DEADBAND = 5


class FanControlError(RuntimeError):
    """Raised when configuration, IPMI or a temperature source fails."""


@dataclass(frozen=True)
class Curve:
    """A piecewise-linear temperature-to-duty curve."""

    points: tuple[tuple[float, float], ...]

    def duty(self, value: float) -> float:
        if not self.points:
            raise FanControlError("empty fan curve")
        if value <= self.points[0][0]:
            return self.points[0][1]
        for (x0, y0), (x1, y1) in zip(self.points, self.points[1:], strict=False):
            if value <= x1:
                if x1 == x0:
                    return max(y0, y1)
                ratio = (value - x0) / (x1 - x0)
                return y0 + ratio * (y1 - y0)
        return self.points[-1][1]


@dataclass(frozen=True)
class Settings:
    zone: int
    poll_seconds: int
    smartctl_path: str
    smartctl_timeout_seconds: int
    disks: tuple[str, ...]
    disk_curve: Curve
    cpu_curve: Curve
    fallback_curve: Curve
    min_percent: int
    max_percent: int
    fail_safe_percent: int
    textfile_path: Path


def validate_curve(raw: object, name: str) -> Curve:
    if not isinstance(raw, list) or len(raw) < 2:
        raise FanControlError(f"{name} must contain at least two [temperature, percent] pairs")
    points: list[tuple[float, float]] = []
    last_temperature: float | None = None
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise FanControlError(f"{name} entries must be [temperature, percent]")
        temperature, percent = item
        if not isinstance(temperature, (int, float)) or not isinstance(percent, (int, float)):
            raise FanControlError(f"{name} entries must be numeric")
        if last_temperature is not None and temperature <= last_temperature:
            raise FanControlError(f"{name} temperatures must be strictly ascending")
        if not 0 <= percent <= 100:
            raise FanControlError(f"{name} percentages must be within 0..100")
        points.append((float(temperature), float(percent)))
        last_temperature = temperature
    return Curve(tuple(points))


def load_settings(path: Path = CONFIG_PATH) -> Settings:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise FanControlError(f"cannot read {path}: {exc}") from exc

    try:
        zone = int(payload["zone"])
        poll_seconds = int(payload["poll_seconds"])
        smartctl_path = str(payload["smartctl_path"])
        smartctl_timeout_seconds = int(payload["smartctl_timeout_seconds"])
        raw_disks = payload["disks"]
        min_percent = int(payload["min_percent"])
        max_percent = int(payload["max_percent"])
        fail_safe_percent = int(payload["fail_safe_percent"])
        textfile_path = Path(payload["textfile_path"])
        disk_curve = validate_curve(payload["disk_curve"], "disk_curve")
        cpu_curve = validate_curve(payload["cpu_curve"], "cpu_curve")
        fallback_curve = validate_curve(payload["fallback_curve"], "fallback_curve")
    except (KeyError, TypeError, ValueError) as exc:
        raise FanControlError(f"invalid configuration: {exc}") from exc

    if not isinstance(raw_disks, list) or not all(isinstance(item, str) for item in raw_disks):
        raise FanControlError("disks must be a list of device paths")
    disks = tuple(raw_disks)

    if zone not in (0, 1):
        raise FanControlError("zone must be 0 or 1")
    if poll_seconds < 30:
        raise FanControlError("poll_seconds must be at least 30")
    if smartctl_timeout_seconds < 1:
        raise FanControlError("smartctl_timeout_seconds must be positive")
    if not disks:
        raise FanControlError("disks must not be empty")
    if not 0 <= min_percent <= max_percent <= 100:
        raise FanControlError("require 0 <= min_percent <= max_percent <= 100")
    if not 0 <= fail_safe_percent <= 100:
        raise FanControlError("fail_safe_percent must be within 0..100")

    return Settings(
        zone=zone,
        poll_seconds=poll_seconds,
        smartctl_path=smartctl_path,
        smartctl_timeout_seconds=smartctl_timeout_seconds,
        disks=disks,
        disk_curve=disk_curve,
        cpu_curve=cpu_curve,
        fallback_curve=fallback_curve,
        min_percent=min_percent,
        max_percent=max_percent,
        fail_safe_percent=fail_safe_percent,
        textfile_path=textfile_path,
    )


def ipmi(*args: str, timeout: int = 15) -> str:
    argv = [IPMITOOL, "-I", "open", *args]
    try:
        result = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FanControlError(f"ipmitool failed: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise FanControlError(f"ipmitool {' '.join(args)} exited {result.returncode}: {detail}")
    return result.stdout.strip()


def fan_mode() -> str:
    output = ipmi(*RAW_FAN_MODE_GET)
    try:
        return output.split()[0].lower()
    except IndexError as exc:
        raise FanControlError(f"unexpected fan mode output: {output!r}") from exc


def ensure_full_mode() -> bool:
    """Return True when the BMC had to be switched back to FULL mode."""
    if fan_mode() == MODE_FULL:
        return False
    ipmi(*RAW_FAN_MODE_SET, MODE_FULL)
    return True


def restore_optimal() -> None:
    ipmi(*RAW_FAN_MODE_SET, MODE_OPTIMAL)


def set_zone(zone: int, percent: int) -> None:
    if not 0 <= percent <= 100:
        raise FanControlError(f"duty out of range: {percent}")
    ipmi(*RAW_ZONE_SET, f"0x{zone:02x}", f"0x{percent:02x}")


def read_zone_duty(zone: int) -> int:
    output = ipmi(*RAW_ZONE_GET, f"0x{zone:02x}")
    try:
        return int(output.split()[0], 16)
    except (IndexError, ValueError) as exc:
        raise FanControlError(f"unexpected zone duty output: {output!r}") from exc


def read_cpu_temperature() -> float | None:
    """Read coretemp Package id 0, falling back to the BMC CPU sensor."""
    for name_path in glob.glob("/sys/class/hwmon/hwmon*/name"):
        try:
            if Path(name_path).read_text(encoding="utf-8").strip() != "coretemp":
                continue
        except OSError:
            continue
        base = Path(name_path).parent
        candidates: list[Path] = []
        for label_path in sorted(base.glob("temp*_label")):
            try:
                label = label_path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if label == "Package id 0":
                candidates.append(label_path.with_name(label_path.name.replace("_label", "_input")))
        if not candidates:
            candidates = sorted(base.glob("temp*_input"))
        for input_path in candidates:
            try:
                return int(input_path.read_text(encoding="utf-8").strip()) / 1000.0
            except (OSError, ValueError):
                continue
    return read_ipmi_temperature("CPU Temp")


def read_disk_temperatures(disks: Sequence[str], smartctl: str, timeout: int) -> dict[str, float]:
    temperatures: dict[str, float] = {}
    for disk in disks:
        argv = [smartctl, "-j", "-A", "-n", "standby", disk]
        try:
            result = subprocess.run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        # smartctl bit 1 means the command failed; standby disks exit with 2.
        if result.returncode & 0x02:
            continue
        try:
            payload = json.loads(result.stdout)
            value = payload["temperature"]["current"]
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
        if isinstance(value, (int, float)):
            device = os.path.basename(os.path.realpath(disk))
            temperatures[device] = float(value)
    return temperatures


def read_ipmi_temperature(sensor: str) -> float | None:
    try:
        output = ipmi("sensor", "get", sensor)
    except FanControlError:
        return None
    for line in output.splitlines():
        if "Sensor Reading" not in line:
            continue
        try:
            return float(line.split(":", 1)[1].split()[0])
        except (IndexError, ValueError):
            return None
    return None


def choose_duty(
    disk_temperature: float | None,
    cpu_temperature: float | None,
    fallback_temperature: float | None,
    disk_curve: Curve,
    cpu_curve: Curve,
    fallback_curve: Curve,
    minimum: float,
    maximum: float,
) -> int:
    candidates: list[float] = []
    if disk_temperature is not None:
        candidates.append(disk_curve.duty(disk_temperature))
    if cpu_temperature is not None:
        candidates.append(cpu_curve.duty(cpu_temperature))
    if not candidates and fallback_temperature is not None:
        candidates.append(fallback_curve.duty(fallback_temperature))
    if not candidates:
        raise FanControlError("no temperature source available")
    duty = max(minimum, min(maximum, max(candidates)))
    return int(round(duty))


def write_metrics(
    path: Path,
    duty: int,
    disk_temperatures: dict[str, float],
    cpu_temperature: float | None,
    last_success: float,
    errors_total: int,
) -> None:
    lines = [
        "# HELP pve_fan_duty_percent Applied IPMI fan-zone duty cycle.",
        "# TYPE pve_fan_duty_percent gauge",
        f"pve_fan_duty_percent {duty}",
        "# HELP pve_fan_max_hdd_celsius Hottest readable HDD temperature.",
        "# TYPE pve_fan_max_hdd_celsius gauge",
    ]
    if disk_temperatures:
        lines.append(f"pve_fan_max_hdd_celsius {max(disk_temperatures.values()):.1f}")
    lines += [
        "# HELP pve_fan_cpu_celsius CPU package temperature.",
        "# TYPE pve_fan_cpu_celsius gauge",
    ]
    if cpu_temperature is not None:
        lines.append(f"pve_fan_cpu_celsius {cpu_temperature:.1f}")
    lines += [
        "# HELP pve_fan_controller_last_success_timestamp_seconds Unix time of the last successful loop.",
        "# TYPE pve_fan_controller_last_success_timestamp_seconds gauge",
        f"pve_fan_controller_last_success_timestamp_seconds {int(last_success)}",
        "# HELP pve_fan_controller_errors_total Control-loop errors since start.",
        "# TYPE pve_fan_controller_errors_total counter",
        f"pve_fan_controller_errors_total {errors_total}",
        "# HELP pve_fan_disk_celsius Per-disk temperature; standby disks are absent.",
        "# TYPE pve_fan_disk_celsius gauge",
    ]
    for device, value in sorted(disk_temperatures.items()):
        lines.append(f'pve_fan_disk_celsius{{device="{device}"}} {value:.1f}')

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


def run(settings: Settings) -> int:
    stop = False

    def request_stop(signum: int, _frame: object) -> None:
        nonlocal stop
        logging.info("received signal %s, stopping", signum)
        stop = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    last_duty: int | None = None
    last_disk_temperatures: dict[str, float] = {}
    last_cpu_temperature: float | None = None
    last_success = 0.0
    errors_total = 0

    logging.info(
        "starting zone=%s poll=%ss disks=%s min=%s max=%s",
        settings.zone,
        settings.poll_seconds,
        len(settings.disks),
        settings.min_percent,
        settings.max_percent,
    )

    try:
        ensure_full_mode()
        # Hold full speed until the first temperature sample is available.
        set_zone(settings.zone, settings.fail_safe_percent)
        while not stop:
            cycle_started = time.monotonic()
            try:
                disk_temperatures = read_disk_temperatures(
                    settings.disks,
                    settings.smartctl_path,
                    settings.smartctl_timeout_seconds,
                )
                cpu_temperature = read_cpu_temperature()
                disk_max = max(disk_temperatures.values()) if disk_temperatures else None
                fallback = None
                if disk_max is None and cpu_temperature is None:
                    fallback = read_ipmi_temperature("Peripheral Temp")

                duty = choose_duty(
                    disk_max,
                    cpu_temperature,
                    fallback,
                    settings.disk_curve,
                    settings.cpu_curve,
                    settings.fallback_curve,
                    settings.min_percent,
                    settings.max_percent,
                )
                mode_changed = ensure_full_mode()
                if (
                    mode_changed
                    or last_duty is None
                    or duty > last_duty
                    or last_duty - duty >= DECREASE_DEADBAND
                ):
                    set_zone(settings.zone, duty)
                    logging.info(
                        "duty %s%% (hdd=%s cpu=%s)",
                        duty,
                        f"{disk_max:.1f}C" if disk_max is not None else "n/a",
                        f"{cpu_temperature:.1f}C" if cpu_temperature is not None else "n/a",
                    )
                    last_duty = duty

                actual_duty = last_duty
                try:
                    actual_duty = read_zone_duty(settings.zone)
                    if actual_duty != last_duty:
                        logging.warning(
                            "BMC reports %s%% while %s%% was requested",
                            actual_duty,
                            last_duty,
                        )
                except FanControlError as exc:
                    logging.warning("could not read back zone %s duty: %s", settings.zone, exc)

                last_disk_temperatures = disk_temperatures
                last_cpu_temperature = cpu_temperature
                last_success = time.time()
                write_metrics(
                    settings.textfile_path,
                    actual_duty,
                    last_disk_temperatures,
                    last_cpu_temperature,
                    last_success,
                    errors_total,
                )
            except FanControlError as exc:
                errors_total += 1
                logging.error("control loop failed: %s", exc)
                try:
                    ensure_full_mode()
                    set_zone(settings.zone, settings.fail_safe_percent)
                    last_duty = settings.fail_safe_percent
                    actual_duty = last_duty
                    try:
                        actual_duty = read_zone_duty(settings.zone)
                    except FanControlError as read_error:
                        logging.warning(
                            "could not read back zone %s duty: %s",
                            settings.zone,
                            read_error,
                        )
                    write_metrics(
                        settings.textfile_path,
                        actual_duty,
                        last_disk_temperatures,
                        last_cpu_temperature,
                        last_success,
                        errors_total,
                    )
                except FanControlError as fail_safe_error:
                    logging.error("fail-safe failed: %s", fail_safe_error)

            while not stop:
                remaining = settings.poll_seconds - (time.monotonic() - cycle_started)
                if remaining <= 0:
                    break
                time.sleep(min(1.0, remaining))
    finally:
        try:
            restore_optimal()
            logging.info("restored BMC Optimal mode")
        except FanControlError as exc:
            logging.error("could not restore BMC Optimal mode: %s", exc)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PVE IPMI fan control")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument(
        "--restore",
        action="store_true",
        help="restore the BMC Optimal mode and exit",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    if args.restore:
        try:
            restore_optimal()
        except FanControlError as exc:
            logging.error("restore failed: %s", exc)
            return 1
        return 0

    try:
        settings = load_settings(args.config)
    except FanControlError as exc:
        logging.error("%s", exc)
        return 1
    try:
        return run(settings)
    except FanControlError as exc:
        logging.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
