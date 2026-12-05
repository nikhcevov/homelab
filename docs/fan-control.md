# Fan control

[Repository overview](../README.md)

Sources: [playbook](../playbooks/pve.yml), [role](../roles/pve_fans/),
[host deltas](../inventory/group_vars/pve/fans.yml), and the
[PVE host guide](pve-host.md).

The PVE host keeps all four physical fans (two front, one rear, one CPU) on
IPMI zone 0. They use three connected headers (`FAN1`-`FAN3`): the front pair
shares one through Arctic PST. `FANA` is zone 1 and is unused on this chassis.
This guide owns the thermal curve, the service, and the recovery procedure.

## Scope

| Item | Value |
| --- | --- |
| Board / BMC | Supermicro X11SSL-WZ (SANGFOR ABOS-1000-D600 OEM), BMC firmware 1.79 |
| Chassis | Jonsbo N4 |
| Drive-bay fans | 2x Arctic P12 Slim PWM PST (front, one header via PST) + 1x Noctua NF-P12 redux-1700 PWM (rear) |
| CPU cooler | Thermalright AXP120-X67; its fan also sits on zone 0 |
| Connected headers | `FAN1`, `FAN2`, `FAN3` |
| Empty headers | `FAN4`, `FANA` |
| RPM readings | 3 for 4 physical fans; the front pair shares one tachometer |
| Controlled zone | 0 (`FAN1`-`FAN4`) |
| Default mode when service stops | BMC `Optimal` (automatic) |
| Service | `pve-fan-control.service` |
| Config | `/etc/pve-fans/config.json` |

The two front fans are daisy-chained with Arctic PST, so the BMC reads one
tachometer for the pair. The CPU fan shares zone 0 with the drive-bay fans:
the daemon's CPU curve is part of the safety envelope, not an optional extra.
Which of `FAN1`-`FAN3` serves which fan does not change the control logic.

Do not move the CPU fan to `FANA` to split the zones. `FANA`/`FAN4` have a
700 RPM lower non-critical threshold, which is too high for a quiet CPU fan and
can trigger a fan fault that raises every fan to full speed.

Check the physical airflow once: the two front fans should be intake and the
rear Noctua should be exhaust, so air moves front-to-back through the drive
cage. A reversed fan fights the intended path and costs several degrees.

PST shares power, PWM and one tachometer. The BMC cannot detect a failure of
the second front fan by itself; inspect both fans periodically. The slim front
fans also have less static pressure than 25 mm models, so if the curve sits at
80-100% for long periods, a standard-depth fan (where clearance allows) will
move more air at the same noise.

`hwmon` is not usable for fan control here: the board does not expose a
Nuvoton PWM device to Linux. Control goes through the BMC with the Supermicro
OEM IPMI commands:

```text
ipmitool -I open raw 0x30 0x45 0x00          # read fan mode
ipmitool -I open raw 0x30 0x45 0x01 0x01     # Full (manual PWM armed)
ipmitool -I open raw 0x30 0x45 0x01 0x02     # Optimal (automatic)
ipmitool -I open raw 0x30 0x70 0x66 0x01 0x00 0x32  # zone 0 = 50%
```

The daemon keeps the BMC in `Full` mode while it runs and returns the BMC to
`Optimal` on stop, including after `SIGKILL`, through `ExecStopPost`.

## Measured baseline

Live check on 2026-12-02, before the role was deployed:

| Reading | Value |
| --- | --- |
| BMC mode | `Optimal` (`0x02`) |
| Zone 0 duty | ~24-38% |
| `FAN1` / `FAN2` / `FAN3` | 300-800 RPM |
| `FAN4` / `FANA` | `No Reading` (empty headers) |
| CPU | 46-58 C |
| System / Peripheral | 37-40 C |

Seven-day disk history from Prometheus (`smartctl_device_temperature`):

| Disk | Model | Max | Avg |
| --- | --- | ---: | ---: |
| `sdb` | Toshiba MG06ACA10TE 10 TB (PBS A, best-effort secondary) | 40 C | 37.6 C |
| `sdc` | WD80EFZZ 8 TB (`tank` mirror) | 42 C | 39.3 C |
| `sdd` | ST8000VN004 8 TB (`tank` mirror) | 46 C | 41.8 C |
| `sde` | Toshiba MG06ACA10TE 10 TB (PBS B) | 48 C | 43.7 C |
| `sdf` | HGST HUS726040ALA610 4 TB (media) | 45 C | 40.8 C |
| `sda` | SanDisk Ultra 3D 1 TB (SSD) | 35 C | 30.7 C |

`sde` is the hottest disk because it is the active PBS B target and toggles
between standby and the nightly backup window. It is the drive the curve is
sized for.

A temporary 50% zone-0 test raised `FAN1`/`FAN2`/`FAN3` to about
1300/1200/900 RPM. In ten minutes the always-on disks dropped about 2 C
(`sdb` 38 -> 37, `sdc` 40 -> 38, `sdd` 42 -> 40, `sdf` 41 -> 39). `sde` was in
standby during the test. The test was reverted to `Optimal`.

## Why not zone 1

`FANA` is electrically controllable, but it is the wrong place to put a quiet
fan on this board:

- `FANA` and `FAN4` have much higher low-RPM thresholds than `FAN1`-`FAN3`:
  lower non-critical is 700 RPM, lower critical 500 RPM, lower non-recoverable
  300 RPM. `FAN1`-`FAN3` use 300/200/100.
- A quiet fan on `FANA` will usually sit below 700 RPM, so the BMC can report a
  fan fault and raise all fans to full speed.
- Zone 1 follows `System Temp` / `Peripheral Temp`, not the disk temperatures.

The existing fans stay on zone 0 and are driven by the disk/CPU curve instead.
`FANA` remains unused.

## Apply

Activation is deliberate. The role default is disabled; this host's
[inventory](../inventory/group_vars/pve/fans.yml) enables it after review:

```yaml
pve_fans_enabled: true
```

Apply only the fan role:

```bash
ansible-playbook playbooks/pve.yml --tags fans --limit great-hornbill
```

For a one-off test on a host where the inventory flag is still false, override
it with `-e pve_fans_enabled=true`.

The role installs `ipmitool` and `smartmontools`, renders
`/etc/pve-fans/config.json`, installs `/usr/local/sbin/pve-fan-control`, and
starts `pve-fan-control.service`.

The `pve_fan_*` metrics need the node_exporter textfile collector. The
`observability` role now adds it; run `--tags fans,observability` once, or let
the next full PVE run apply it. Fan control itself does not depend on the
collector.

## Verify

On the PVE host:

```bash
systemctl status pve-fan-control
journalctl -u pve-fan-control -n 50 --no-pager
ipmitool -I open raw 0x30 0x45 0x00      # expect 01 (Full)
ipmitool -I open sdr type fan            # all three connected fans above 300 RPM
curl -s 10.77.0.1:9100/metrics | grep pve_fan_
```

Expected metrics:

```text
pve_fan_duty_percent 50
pve_fan_max_hdd_celsius 40.0
pve_fan_cpu_celsius 58.0
pve_fan_controller_last_success_timestamp_seconds ...
pve_fan_disk_celsius{device="sdd"} 40.0
```

`pve_fan_duty_percent` is read back from the BMC after each apply, so a
temporary BMC safety override to 100% is visible even when the curve requested
less.

Confirm that standby disks are not woken: `pve_fan_disk_celsius` must omit a
disk while it is in standby, and `smartctl -i` `Start_Stop_Count` must not grow
from controller polling. Do not lower `poll_seconds` below 120 without repeating
that check.

## Tune

The curve is `[temperature_c, duty_percent]` pairs in
[role defaults](../roles/pve_fans/defaults/main.yml):

- `pve_fans_disk_curve`: drives the zone from the hottest readable HDD.
  The 50% plateaus at 38-40 C are the current baseline; 42 C maps to 65%, and
  48 C reaches 100%.
- `pve_fans_cpu_curve`: CPU protection while the BMC is in manual mode.
- `pve_fans_min_percent`: floor, currently 50%. In the 50% test `FAN3` ran
  at ~900-1000 RPM, well above its 200 RPM lower-critical threshold.
- `pve_fans_fail_safe_percent`: 100% when no temperature can be read.
- `pve_fans_poll_seconds`: 120. HDD thermal mass is slow; faster polling only
  adds SMART traffic.

Change one value at a time, rerun the `fans` tag, and compare at least one
nightly backup cycle. Do not chase a single sample.

## Recover

Stop the service to return the BMC to automatic control:

```bash
systemctl stop pve-fan-control
ipmitool -I open raw 0x30 0x45 0x00   # expect 02 (Optimal)
```

If the service or a failed start leaves the BMC in `Full` mode, restore it
directly:

```bash
ipmitool -I open raw 0x30 0x45 0x01 0x02
```

If IPMI is unreachable, use the BMC web interface or the IPMI/console path from
[PVE host recovery](pve-host.md#recover). A BMC cold reset or AC power cycle
also clears manual mode, but treat it as an escalation, not a routine step.

Do not leave the BMC in `Full` mode with a low fixed duty and no controller:
the BMC's automatic CPU protection is suspended in that state.
