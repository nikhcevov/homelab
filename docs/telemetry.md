# Telemetry archive

[Repository overview](../README.md) · [Observability](observability.md) · [Monitoring](monitoring.md)

Sources: [telemetry Compose stack](../compose/telemetry/), [collector](../compose/telemetry/collector/),
[telemetry role](../roles/telemetry/), [Prometheus scrape config](../compose/observability/prometheus.yml.j2),
and the [compose stack inventory](../inventory/group_vars/docker/compose.yml).

This is the passive long-term data collector for later anomaly detection and
capacity work. It reads Prometheus and the Docker API and receives Grafana
webhooks; it does not write to them and it is not part of alert delivery. If the
collector is down, ntfy and Grafana Alerting continue to work.

Prometheus keeps 30 days. The collector keeps a smaller, explainable metric
selection for two years and an append-only event log for alerts, container
lifecycle, topology and human feedback. The first dataset is deliberately not
"all 11k series": a stable 1k-series view is cheaper to query and easier to
explain.

## What is collected

| Source | Data | Cadence |
| --- | --- | --- |
| Prometheus | Host, filesystem, disk, network, container, SMART, UPS, PVE and scrape-health aggregates | 60 s step, archived every 5 min |
| Grafana Alerting | Firing/resolved events, labels, annotations and values | webhook |
| Docker API | Container/image create, start, die, stop, kill, OOM, health and update events | streaming |
| Docker API | Daily container topology: image, state, labels, ports, mounts, networks | daily |
| Humans | Alert feedback (`tp`/`fp`/`benign`/`unknown`) and incident records | on demand |
| Future callers | Generic events and deployment records | on demand |

Grafana keeps current rule state, but not a durable history of when an alert
fired and resolved. The provisioned `ntfy-alerts` and `ntfy-critical` contact
points fan out to the collector webhook as well as ntfy, so the collector
records the same notification transitions without a Grafana API credential.
Docker events fill a gap that cAdvisor does not cover reliably on this host
(OOM kills, exit codes, restarts).

## Data layout

The collector runs as UID/GID `65534` and writes under `/mnt/appdata/telemetry`:

```text
/mnt/appdata/telemetry/
  telemetry.db                 # events, feedback, incidents, deployments, topology
  metrics/date=YYYY-MM-DD/hour=HH.csv.gz
  .metrics.lock
```

The CSV files are intentionally simple: `ts_utc, entity_type, entity_id,
metric, value, labels_json`. `entity_id` is stable and joins metrics, events and
topology, for example `pve`, `docker-1:/mnt/appdata`,
`docker-1/immich/database` or `pve:cyberpower`.

SQLite tables:

| Table | Contents |
| --- | --- |
| `events` | append-only source events with raw JSON payload and labels |
| `alert_feedback` | one human label per alert fingerprint |
| `incidents` | incident start/end, summary, root cause, actions |
| `deployments` | playbook/CI deployment records and changed/failed tasks |
| `topology` | daily point-in-time container and host attributes |
| `collector_state` | last successful timestamp per archive query and job |

## Retention and resource budget

- Prometheus stays at 30 days; no retention change.
- Metric archive: 60 s step, 730 days. A 10-minute sample on 2026-12-03 produced
  11,385 rows / 108 KB gzip; the 20-day backfill on 2026-12-05 produced 203 MB
  (about 3.7 GB/year for the current catalogue). Set `ARCHIVE_STEP_SECONDS=300`
  to cut storage roughly fivefold if capacity work matters more than short
  spikes.
- Events, feedback, incidents and topology: kept indefinitely; they are small.
- Raw Loki logs are unchanged at 720 hours.
- Container cap: `384m` memory, `1.0` CPU, 128 PIDs. The collector is one
  Python process and one Docker socket proxy; no new database server or TSDB.

The initial 30-day backfill is one short burst of Prometheus reads. It is
chunked in six-hour windows and can run while the collector is live; a file
lock serialises writers.

## Apply

The telemetry stack needs the existing `observability_observability` network,
so deploy observability first if it is absent. The source is copied by the
`telemetry` role before `compose_stacks` starts the container.

```bash
ansible-playbook playbooks/docker.yml --limit docker-1 --tags telemetry,compose \
  -e '{"compose_stacks":["telemetry"],"compose_data_restored":true}'
```

The `compose_data_restored=true` override is the existing restore-gate
authorization; it is not a substitute for the restored-data marker. A full
`playbooks/docker.yml` run also deploys telemetry because it is in
`compose_stacks`.

Code-only updates:

```bash
ansible-playbook playbooks/docker.yml --limit docker-1 --tags telemetry,compose \
  -e '{"compose_stacks":["telemetry"],"compose_data_restored":true}'
```

The role hashes the collector sources into `TELEMETRY_CODE_VERSION`; a code
change therefore changes the rendered `.env` and recreates the container.

## Verify

Run on `docker-1`:

```bash
docker ps --filter name=telemetry
curl -fsS http://127.0.0.1:9101/health
curl -fsS http://127.0.0.1:9101/metrics | head
docker logs --tail=50 telemetry-collector
```

Expected:

- `telemetry-collector` and `telemetry-docker-proxy` are running;
- `/health` reports `status: ok` and recent `archive`, `grafana_alerts` and
  `topology` successes;
- Prometheus target `telemetry` is `UP`;
- `/mnt/appdata/telemetry/metrics` contains today's `date=` directory and the
  hourly CSV files grow;
- `telemetry_archive_lag_seconds` stays well below the 300 s archive interval.

Check the Prometheus target from Grafana or:

```bash
curl -fsS 'http://127.0.0.1:9090/api/v1/query?query=up%7Bjob%3D%22telemetry%22%7D'
```

## Backfill

The collector archives the last 15 minutes on startup. To pull the available
Prometheus history:

```bash
docker exec telemetry-collector python /app/telemetry.py backfill --days 30
```

The command prints the number of rows written. It is safe to run while the
service is up; writers are serialised by `/data/.metrics.lock`, and the backfill
stops at the first live sample per query to avoid appending duplicates.
Prometheus still only has its own retention window, so a later backfill cannot
recover data older than 30 days.

## Alert feedback

Every Grafana alert has a stable fingerprint. List recent alert events:

```bash
docker exec telemetry-collector python /app/telemetry.py alerts --limit 20
```

Record a label and optional cause:

```bash
docker exec telemetry-collector python /app/telemetry.py label \
  --fingerprint <fingerprint> --label fp --note "PBS backup window" \
  --root-cause "expected I/O burst"
```

Labels are `tp` (true positive), `fp` (false positive), `benign` (expected
state) and `unknown`. Ten to twenty labels per week are enough to make the
event log useful; the label is attached to the fingerprint, so a recurring
alert is labelled once.

Incidents and deployments can be posted to the collector API:

```bash
curl -fsS http://127.0.0.1:9101/incidents -H 'Content-Type: application/json' -d '{
  "id": "2026-12-03-immich-5xx",
  "started_at": "2026-12-03T18:00:00+00:00",
  "severity": "warning",
  "title": "Immich 5xx after update",
  "root_cause": "container restart race"
}'
```

`TELEMETRY_TOKEN` is empty by default because the API is only published on
loopback; set it and send `Authorization: Bearer <token>` if another host or
operator tool needs write access.

## Query examples

DuckDB reads the hourly gzip files directly:

```sql
SELECT ts_utc, entity_id, value
FROM read_csv_auto('/mnt/appdata/telemetry/metrics/date=2026-12-*/hour=*.csv.gz')
WHERE metric = 'node_cpu_busy_percent'
ORDER BY ts_utc;
```

SQLite is for events and labels:

```bash
docker exec telemetry-collector python -c '
import sqlite3
c = sqlite3.connect("/data/telemetry.db")
for row in c.execute("select ts_utc, kind, entity_id, title from events order by id desc limit 20"):
    print(row)
'
```

## Privacy and limits

- The collector stores no photo, document, finance, DNS or HTTP content.
- Grafana alert payloads may contain hostnames, labels and runbook URLs; the
  SQLite file is on the PBS-backed appdata disk. Do not publish it.
- The Docker socket is exposed only to the socket proxy, which allows read-only
  event/container/image/info endpoints and denies `POST`.
- The Grafana webhook is reachable only on the private observability network;
  no admin credential is stored in the collector. The optional API poller is
  disabled unless a dedicated service-account token is configured.
- Alert feedback is intentionally append-only in the event log; corrections
  update `alert_feedback` but do not rewrite history.
- Entity IDs use the Compose project and service, so replicas of one service
  collapse into one entity. This homelab does not run replicated Compose
  services; revisit if that changes.
- The current SMART exporter target can be down independently; those metrics
  are simply absent and the rest of the archive continues.

## Next sources

P0 is deliberately limited to telemetry and alerting. The next useful additions
are Gatus latency/status, PVE/PBS task outcomes, host cron transition events,
SMART/ZFS/UPS event records, Caddy access logs and blackbox probes. Business
snapshots from Immich, Paperless, Sure and the media stack belong to a later
step so their read-only credentials can be handled deliberately.
