# Observability

[Repository overview](../README.md) · [Monitoring](monitoring.md)

Sources: [observability Compose stack](../compose/observability/), [agent role](../roles/observability_agents/), [Docker stack inventory](../inventory/group_vars/docker/compose.yml), and the [archived implementation plan](archive/implementation-plans/2026-11-16-observability-stack.md).

This guide covers the local metrics and log stack. Gatus is the external
availability watcher; it is not replaced by Grafana.

## Layers

| Layer | Where | Covers |
| --- | --- | --- |
| Grafana / Prometheus / Loki | `docker-1` | dashboards, metrics history, log search |
| node_exporter | PVE and `docker-1` | host CPU, memory, filesystems, network |
| smartctl_exporter | PVE only | disk SMART health and temperature |
| nut_exporter | PVE only | UPS status, battery charge and runtime |
| cAdvisor | `docker-1` | per-container Docker metrics |
| pve-exporter | `docker-1` | Proxmox API: nodes, guests, storage, backups |
| Grafana Alloy | PVE and `docker-1` | journald and Docker log shipping |
| Telemetry collector | `docker-1` | long-term metric archive and alert/container event log |

`docker-1` is the only Docker host. The PVE host keeps no Docker daemon.

## Addresses and ports

| Service | Bind | Exposure |
| --- | --- | --- |
| Grafana | `127.0.0.1:3000` on `docker-1` | Caddy `http://grafana.home.arpa`, tailnet only |
| Prometheus | `127.0.0.1:9090` on `docker-1` | loopback only |
| Loki | `10.77.0.2:3100` on `docker-1` | private `vmbr1` only |
| cAdvisor | Compose network | not published |
| pve-exporter | Compose network | not published |
| node_exporter PVE | `10.77.0.1:9100` | private `vmbr1` only |
| smartctl_exporter PVE | `10.77.0.1:9633` | private `vmbr1` only |
| nut_exporter PVE | `10.77.0.1:9199` | private `vmbr1` only |
| node_exporter Docker | `10.77.0.2:9100` | private `vmbr1` only |
| Alloy | host-local | pushes to Loki only |

Do not publish Prometheus, Loki, cAdvisor, pve-exporter, or the host exporters to
the LAN or internet.

## Data and retention

| Path | Contents |
| --- | --- |
| `/mnt/appdata/observability/prometheus/data` | Prometheus TSDB |
| `/mnt/appdata/observability/loki/data` | Loki chunks and index |
| `/mnt/appdata/observability/grafana/data` | Grafana SQLite/config |
| `/mnt/appdata/observability/grafana/provisioning` | datasource provisioning |
| `/mnt/appdata/observability/prometheus/prometheus.yml` | scrape config |
| `/mnt/appdata/telemetry/telemetry.db` | alert/container events, feedback, incidents, topology |
| `/mnt/appdata/telemetry/metrics/` | long-term CSV.gz metric archive |
| `/mnt/appdata/observability/loki/loki-config.yml` | Loki config |
| `/opt/compose/observability/.env` | root-only Compose secrets, including the PVE token |

Prometheus keeps `30d` and caps the TSDB at `8GB`. Loki keeps `720h`, uses
filesystem storage, and allows `8 MB/s` with a `16 MB` burst so Alloy can absorb
the initial Docker-log tail without dropping entries. This is sized for the
current appdata headroom. Measure ingestion before extending to 90 or 365 days;
one year needs external storage.

## Telemetry archive

A separate passive collector keeps a two-year, one-minute metric archive plus
Grafana alert and Docker lifecycle events under `/mnt/appdata/telemetry`. It is
not in the alert delivery path and has its own `384m`/`1.0` CPU caps. Deploy,
verify and query it with [Telemetry archive](telemetry.md).

## Resource ceilings

| Service | Limit |
| --- | ---: |
| Grafana | `512m` |
| Prometheus | `1g` |
| Loki | `512m` |
| pve-exporter | `128m` |
| cAdvisor | `384m` |
| node_exporter | `128M` systemd |
| smartctl_exporter | `128M` systemd |
| nut_exporter | `64M` systemd |
| Alloy | `256M` systemd |

These are hard caps, not reservations. Re-measure with `docker stats`,
`memory.peak`, and `free -h` after a full workload cycle before tightening.

## Proxmox access

`pve-exporter` uses user `prometheus@pve` and token `observability` with
`PVEAuditor` on `/`. The token is stored as `vault_pve_exporter_token`, passed
through the root-only Compose environment, and is read-only. `PVE_VERIFY_SSL=false`
is limited to the private tailnet path. The scrape target is the PVE tailnet address
(`observability_pve_api_target`) because the PVE management filter blocks port
8006 on the host-only bridge. Rotate it with:

```bash
pveum user token remove prometheus@pve observability
pveum user token add prometheus@pve observability --privsep 0
```

Update the vault value and redeploy the observability stack after rotation.
Do not expose the exporter.

## SMART and HDD standby

`smartctl_exporter` runs only on the PVE host with:

```text
--smartctl.powermode-check=standby
--smartctl.interval=300s
--smartctl.device-exclude=sdb
```

The exclude is the disabled A disk: it is not mounted or used by PBS, and a
SMART scan can wake it. B remains monitored. After a standby interval, verify
that polling does not increase `Start_Stop_Count` or wake the 10 TB disks. Do
not lower the interval without repeating that observation.

## UPS

`nut_exporter` runs only on the PVE host, reads the local NUT server at
`127.0.0.1:3493`, and exposes `network_ups_tools_*` metrics on
`10.77.0.1:9199`. The NUT password is rendered into `/etc/nut-exporter.env`
with mode `0600`; it is not in the unit file.

Current alert conditions are `OB=1` (on battery), `LB=1` (low battery), and
`OVER=1` (overload). Battery charge and runtime are scraped for dashboards and
manual inspection.

## Deploy

Agents:

```bash
ansible-playbook playbooks/pve.yml --tags observability
ansible-playbook playbooks/docker.yml --tags observability
```

Stack:

```bash
ansible-playbook playbooks/docker.yml --limit docker-1 --tags compose \
  -e '{"compose_stacks":["caddy-cloudflare","observability"],"compose_data_restored":true}'
```

The `compose_data_restored=true` override is required by the existing restore
gate; it is not a substitute for the restored-data marker.

## Verify

```bash
curl -fsS http://127.0.0.1:3000/api/health
curl -fsS http://127.0.0.1:9090/-/ready
curl -fsS http://10.77.0.2:3100/ready
curl -fsS http://10.77.0.1:9100/metrics | grep node_uname_info
curl -fsS http://10.77.0.1:9633/metrics | grep smartctl_version
curl -fsS 'http://10.77.0.1:9199/ups_metrics?ups=cyberpower' | grep network_ups_tools_ups_status
curl -fsS http://127.0.0.1:9101/health
```

The telemetry archive is documented separately in [Telemetry archive](telemetry.md).

Open `http://grafana.home.arpa` through Caddy/Tailscale. Check Prometheus
targets: `prometheus`, `node-pve`, `node-docker`, `smartctl-pve`, `cadvisor`,
`pve`, `nut`, and `telemetry` must be `UP`.

## Dashboards and alerts

Datasources are provisioned from
`compose/observability/grafana-datasources.yml.j2`. Dashboards are provisioned
from `compose/observability/dashboards/*.json` through
`compose/observability/grafana-dashboards.yml.j2`; UI edits are not the source
of truth and will be overwritten.

The daily overview is Homelab Overview
(`/d/homelab-overview/homelab-overview`). Supporting dashboards are Node
Exporter Full (`/d/rYdddlPWk/node-exporter-full`), cAdvisor
(`/d/pMEd7m0Mz/cadvisor-exporter`), PVE
(`/d/pve-via-prometheus/proxmox-via-prometheus`), Disk Health
(`/d/disk-health/disk-health`), and Logs & Errors
(`/d/logs-errors/logs-and-errors`). Docker logs carry `container`,
`compose_project`, and `service` labels; the observability containers are
excluded to prevent a log-feedback loop. The Logs & Errors dashboard has a
`Container` variable (`All` by default). The `Container logs (selected range)`
panel shows all logs from the selected range for the chosen containers; the
volume and error timeseries use the same variable and the dashboard interval. The cAdvisor scrape relabels the
Compose service label to `name` and the instance to `docker-1`. Disk
temperatures and SMART health come from `smartctl_device_temperature` and
`smartctl_device_smart_status`. Disk Health also exposes raw SMART counters:
reallocated, pending, offline uncorrectable, CRC errors, power-on hours, power
cycles, start/stop and load cycles.

Alert rules, contact points, and notification policies are provisioned from
`compose/observability/alerting/` through the same file provider. The contact
point URLs are rendered from vaulted ntfy topics; the rule data and routing are
static YAML. UI edits to these resources are not the source of truth. Restart
Grafana after changing an alerting file: the 2026-12-02 audit showed that the
bind-mounted rule file was not hot-reloaded by the file provider.

Grafana Alerting has two contact points: `ntfy-alerts` for the normal alerts
topic and `ntfy-critical` for the critical topic. Each fans out to the ntfy
webhook (`?template=grafana`) and the passive telemetry collector, so alert
history is recorded without putting the collector in the delivery path. Every
rule sets `notification_settings.receiver` explicitly; Grafana's autogenerated
routes otherwise take precedence over a generic severity route. Critical rules
use a 10s group wait and 2h repeat interval; warning rules use 30s and 4h.

Presentation is defined once in [Notifications](notifications.md). Grafana
contact points use a title template and a Markdown message template; the
webhook URL enables Markdown rendering. Alert actions and the Gatus/Grafana
overlap policy are in [Monitoring runbooks](runbooks/monitoring.md).

The log volume alert is a Loki query, not a Prometheus metric. It compares each
container's `count_over_time` for the last 5 minutes with the same window one
hour earlier and fires above 10x with at least 1500 lines, or above 100000 lines
in 5 minutes regardless of the baseline. It stays pending for 2 minutes so short
bursts still page while steady traffic does not. The absolute floor keeps
low-volume containers from alerting on a handful of extra lines; the absolute
ceiling catches floods that a high baseline would hide. The hourly baseline is
deliberately short: a sustained flood that plateaus for more than an hour no
longer looks like a spike, so pair it with the memory and container health rules
when diagnosing. Grafana datasource UIDs are pinned in
`grafana-datasources.yml.j2` because provisioned rules and dashboards embed
them.

Configured rules:

| Rule | For | Severity |
| --- | ---: | --- |
| Scrape target down (includes `nut`) | 5m | critical |
| Filesystem above 85% | 15m | warning |
| Disk temperature above 50C | 10m | warning |
| SMART health failed | 5m | critical |
| SMART pending or reallocated sectors | 5m | critical |
| SMART CRC errors increasing | 10m | warning |
| PVE storage above 85% | 15m | warning |
| ZFS pool not online | 5m | critical |
| UPS on battery | 1m | critical |
| UPS low battery | 1m | critical |
| UPS overloaded | 5m | warning |
| Inode usage above 90% | 15m | warning |
| Docker container unhealthy | 5m | warning |
| Docker container restart loop | 10m | warning |
| Docker container OOM kill | 1m | critical |
| Container log volume spike | 2m | warning |
| Container memory above 90% of limit | 10m | warning |
| NTP not synchronized | 5m | warning |
| NTP offset above 250ms | 10m | warning |
| UPS battery charge below 50% | 5m | warning |
| Telemetry archive stale | 10m | warning |

The ntfy webhook tests returned HTTP 200. The collector fan-out is verified in
[Telemetry archive](telemetry.md). External availability checks, including TLS
certificate expiry, are owned by [Gatus](monitoring.md), not Grafana.

## Rollback

Stop the local stack while keeping data:

```bash
ansible-playbook playbooks/docker.yml --limit docker-1 --tags compose \
  -e '{"compose_stacks":["caddy-cloudflare"],"compose_data_restored":true}'
```

Then remove the observability containers and leave `/mnt/appdata/observability`
intact for inspection. Disable the agent units on both hosts if the stack will
not be restored:

```bash
systemctl disable --now node_exporter smartctl_exporter alloy
```

Do not delete data until the retention and backup decision is recorded.

## Known limits

- Loki indexes labels, not every word; queries scan chunks.
- cAdvisor is privileged because it reads Docker/cgroup data; keep it pinned and
  loopback-only.
- `container_oom_events_total` stays `0` on this cgroup v2 host even when Docker
  reports `OOMKilled=true`, and `container_start_time_seconds` is absent while a
  container is restarting. The explicit OOM-kill and restart-loop rules
  therefore miss that failure mode; memory pressure and log volume are the
  working signals. Do not remove the explicit rules without replacing them with
  a Docker API/event source.
- The stack shares the PVE failure domain with `docker-1`; external Gatus remains
  the only off-host alert path.
- The current 4C/8T host is the next bottleneck after memory; adding more
  guests does not add CPU.
