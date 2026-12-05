"""Static configuration and metric catalogue for the telemetry collector."""

from __future__ import annotations

from dataclasses import dataclass, field
import os


@dataclass(frozen=True)
class QuerySpec:
    """One PromQL expression and how its result maps to an entity."""

    name: str
    query: str
    entity_type: str
    entity_labels: tuple[str, ...]
    keep_labels: tuple[str, ...] = ()
    entity_map: dict[str, str] = field(default_factory=dict)
    entity_prefix: str = ""
    entity_sep: str = ":"
    entity_first: bool = False


def env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


PROMETHEUS_URL = env("PROMETHEUS_URL", "http://prometheus:9090").rstrip("/")
GRAFANA_URL = env("GRAFANA_URL", "http://grafana:3000").rstrip("/")
GRAFANA_USER = env("GRAFANA_USER", "admin")
GRAFANA_PASSWORD = env("GRAFANA_PASSWORD")
GRAFANA_POLL_ENABLED = env("GRAFANA_POLL_ENABLED", "false").lower() in {"1", "true", "yes"}
DOCKER_PROXY_URL = env("DOCKER_PROXY_URL", "http://docker-proxy:2375").rstrip("/")
DATA_DIR = env("DATA_DIR", "/data")
HTTP_LISTEN = env("HTTP_LISTEN", "0.0.0.0")
HTTP_PORT = env_int("HTTP_PORT", 9101)
ARCHIVE_INTERVAL_SECONDS = env_int("ARCHIVE_INTERVAL_SECONDS", 300)
ARCHIVE_STEP_SECONDS = env_int("ARCHIVE_STEP_SECONDS", 60)
ALERT_POLL_SECONDS = env_int("ALERT_POLL_SECONDS", 30)
TOPOLOGY_INTERVAL_SECONDS = env_int("TOPOLOGY_INTERVAL_SECONDS", 86400)
METRICS_RETENTION_DAYS = env_int("METRICS_RETENTION_DAYS", 730)
INITIAL_LOOKBACK_SECONDS = env_int("INITIAL_LOOKBACK_SECONDS", 900)
TELEMETRY_TOKEN = env("TELEMETRY_TOKEN")
LOG_LEVEL = env("LOG_LEVEL", "INFO").upper()
SCHEMA_VERSION = 1

HOST_ENTITY_MAP = {
    "10.77.0.1:9100": "pve",
    "10.77.0.2:9100": "docker-1",
}

UPS_ENTITY_MAP = {
    "10.77.0.1:9199": "cyberpower",
}


# The archive deliberately keeps a small, explainable set of aggregates rather
# than all 11k Prometheus series. Add a query here when a new signal is needed;
# the collector will backfill it only from Prometheus retention.
METRIC_QUERIES: tuple[QuerySpec, ...] = (
    # Host CPU, memory, load and pressure.
    QuerySpec(
        "node_cpu_busy_percent",
        '100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))',
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_cpu_iowait_percent",
        '100 * avg by (instance) (rate(node_cpu_seconds_total{mode="iowait"}[5m]))',
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec("node_load1", "node_load1", "host", ("instance",), ("instance",), HOST_ENTITY_MAP),
    QuerySpec("node_load5", "node_load5", "host", ("instance",), ("instance",), HOST_ENTITY_MAP),
    QuerySpec("node_load15", "node_load15", "host", ("instance",), ("instance",), HOST_ENTITY_MAP),
    QuerySpec(
        "node_memory_available_ratio",
        "node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_memory_swap_used_ratio",
        "(node_memory_SwapTotal_bytes - node_memory_SwapFree_bytes) / node_memory_SwapTotal_bytes",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_pressure_cpu_waiting_ratio",
        "rate(node_pressure_cpu_waiting_seconds_total[5m])",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_pressure_memory_waiting_ratio",
        "rate(node_pressure_memory_waiting_seconds_total[5m])",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_pressure_io_waiting_ratio",
        "rate(node_pressure_io_waiting_seconds_total[5m])",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    # Filesystems and disks.
    QuerySpec(
        "node_filesystem_avail_ratio",
        'node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|ramfs|autofs"} / node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs|ramfs|autofs"}',
        "filesystem",
        ("instance", "mountpoint"),
        ("mountpoint", "device", "fstype"),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_filesystem_inode_used_ratio",
        '1 - (node_filesystem_files_free{fstype!~"tmpfs|overlay|squashfs|ramfs|autofs"} / node_filesystem_files{fstype!~"tmpfs|overlay|squashfs|ramfs|autofs"})',
        "filesystem",
        ("instance", "mountpoint"),
        ("mountpoint", "device", "fstype"),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_filesystem_readonly",
        'node_filesystem_readonly{fstype!~"tmpfs|overlay|squashfs|ramfs|autofs"}',
        "filesystem",
        ("instance", "mountpoint"),
        ("mountpoint", "device", "fstype"),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_disk_read_bytes_rate",
        'rate(node_disk_read_bytes_total{device=~"sd[a-z]+|nvme[0-9]+n[0-9]+"}[5m])',
        "disk",
        ("instance", "device"),
        ("device", "model"),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_disk_written_bytes_rate",
        'rate(node_disk_written_bytes_total{device=~"sd[a-z]+|nvme[0-9]+n[0-9]+"}[5m])',
        "disk",
        ("instance", "device"),
        ("device", "model"),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_disk_io_time_ratio",
        'rate(node_disk_io_time_seconds_total{device=~"sd[a-z]+|nvme[0-9]+n[0-9]+"}[5m])',
        "disk",
        ("instance", "device"),
        ("device", "model"),
        HOST_ENTITY_MAP,
    ),
    # Network interfaces, excluding the container/virtual churn.
    QuerySpec(
        "node_network_receive_bytes_rate",
        'rate(node_network_receive_bytes_total{device!~"lo|veth.*|docker.*|br-.*|virbr.*"}[5m])',
        "network",
        ("instance", "device"),
        ("device",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_network_transmit_bytes_rate",
        'rate(node_network_transmit_bytes_total{device!~"lo|veth.*|docker.*|br-.*|virbr.*"}[5m])',
        "network",
        ("instance", "device"),
        ("device",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_network_receive_errors_rate",
        'rate(node_network_receive_errs_total{device!~"lo|veth.*|docker.*|br-.*|virbr.*"}[5m])',
        "network",
        ("instance", "device"),
        ("device",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_network_transmit_errors_rate",
        'rate(node_network_transmit_errs_total{device!~"lo|veth.*|docker.*|br-.*|virbr.*"}[5m])',
        "network",
        ("instance", "device"),
        ("device",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_network_receive_drops_rate",
        'rate(node_network_receive_drop_total{device!~"lo|veth.*|docker.*|br-.*|virbr.*"}[5m])',
        "network",
        ("instance", "device"),
        ("device",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_network_transmit_drops_rate",
        'rate(node_network_transmit_drop_total{device!~"lo|veth.*|docker.*|br-.*|virbr.*"}[5m])',
        "network",
        ("instance", "device"),
        ("device",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_network_up",
        'node_network_up{device!~"lo|veth.*|docker.*|br-.*|virbr.*"}',
        "network",
        ("instance", "device"),
        ("device",),
        HOST_ENTITY_MAP,
    ),
    # Clock and hardware sensors.
    QuerySpec(
        "node_timex_offset_seconds",
        "node_timex_offset_seconds",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_timex_sync_status",
        "node_timex_sync_status",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_hwmon_temp_celsius",
        "node_hwmon_temp_celsius",
        "sensor",
        ("instance", "chip", "sensor"),
        ("chip", "sensor"),
        HOST_ENTITY_MAP,
    ),
    # ZFS ARC and pool state.
    QuerySpec(
        "node_zfs_arc_hit_ratio",
        "rate(node_zfs_arc_hits[5m]) / (rate(node_zfs_arc_hits[5m]) + rate(node_zfs_arc_misses[5m]))",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "node_zfs_zpool_state",
        "node_zfs_zpool_state",
        "zpool",
        ("instance", "zpool"),
        ("state", "zpool"),
        HOST_ENTITY_MAP,
    ),
    # Docker containers through cAdvisor.
    QuerySpec(
        "container_cpu_usage_rate",
        'rate(container_cpu_usage_seconds_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_memory_rss_bytes",
        'container_memory_rss{name!=""}',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_memory_working_set_bytes",
        'container_memory_working_set_bytes{name!=""}',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_memory_limit_ratio",
        'container_memory_rss{name!=""} / (container_spec_memory_limit_bytes{name!=""} > 0)',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_network_receive_bytes_rate",
        'rate(container_network_receive_bytes_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name", "interface"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_network_transmit_bytes_rate",
        'rate(container_network_transmit_bytes_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name", "interface"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_fs_reads_bytes_rate",
        'rate(container_fs_reads_bytes_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name", "device"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_fs_writes_bytes_rate",
        'rate(container_fs_writes_bytes_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name", "device"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_start_time_seconds",
        'container_start_time_seconds{name!=""}',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_health_state",
        'container_health_state{name!=""}',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_oom_events_total",
        'container_oom_events_total{name!=""}',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_pressure_cpu_waiting_ratio",
        'rate(container_pressure_cpu_waiting_seconds_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_pressure_memory_waiting_ratio",
        'rate(container_pressure_memory_waiting_seconds_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    QuerySpec(
        "container_pressure_io_waiting_ratio",
        'rate(container_pressure_io_waiting_seconds_total{name!=""}[5m])',
        "container",
        ("compose_project", "name"),
        ("compose_project", "name"),
        entity_prefix="docker-1",
        entity_sep="/",
    ),
    # SMART. The exporter is currently a separate target; missing data is fine.
    QuerySpec(
        "smartctl_device_temperature_celsius",
        'smartctl_device_temperature{temperature_type="current"}',
        "disk",
        ("device",),
        ("device", "model", "serial"),
        entity_prefix="pve",
    ),
    QuerySpec(
        "smartctl_device_smart_status",
        "smartctl_device_smart_status",
        "disk",
        ("device",),
        ("device", "model", "serial"),
        entity_prefix="pve",
    ),
    QuerySpec(
        "smartctl_device_power_on_seconds",
        "smartctl_device_power_on_seconds",
        "disk",
        ("device",),
        ("device", "model", "serial"),
        entity_prefix="pve",
    ),
    QuerySpec(
        "smartctl_device_power_cycle_count",
        "smartctl_device_power_cycle_count",
        "disk",
        ("device",),
        ("device", "model", "serial"),
        entity_prefix="pve",
    ),
    QuerySpec(
        "smartctl_device_attribute_raw",
        'smartctl_device_attribute{attribute_name=~"Current_Pending_Sector|Reallocated_Sector_Ct|Offline_Uncorrectable|UDMA_CRC_Error_Count|Power_On_Hours|Power_Cycle_Count|Start_Stop_Count|Load_Cycle_Count|Temperature_Celsius", attribute_value_type="raw"}',
        "disk",
        ("device",),
        ("device", "attribute_name", "model"),
        entity_prefix="pve",
    ),
    QuerySpec(
        "smartctl_device_smartctl_exit_status",
        "smartctl_device_smartctl_exit_status",
        "disk",
        ("device",),
        ("device", "model"),
        entity_prefix="pve",
    ),
    # UPS.
    QuerySpec(
        "ups_battery_charge_percent",
        "network_ups_tools_battery_charge",
        "ups",
        ("instance",),
        ("instance",),
        UPS_ENTITY_MAP,
        entity_prefix="pve",
    ),
    QuerySpec(
        "ups_battery_runtime_seconds",
        "network_ups_tools_battery_runtime",
        "ups",
        ("instance",),
        ("instance",),
        UPS_ENTITY_MAP,
        entity_prefix="pve",
    ),
    QuerySpec(
        "ups_load_percent",
        "network_ups_tools_ups_load",
        "ups",
        ("instance",),
        ("instance",),
        UPS_ENTITY_MAP,
        entity_prefix="pve",
    ),
    QuerySpec(
        "ups_input_voltage_volts",
        "network_ups_tools_input_voltage",
        "ups",
        ("instance",),
        ("instance",),
        UPS_ENTITY_MAP,
        entity_prefix="pve",
    ),
    QuerySpec(
        "ups_status",
        "network_ups_tools_ups_status",
        "ups",
        ("instance",),
        ("flag",),
        UPS_ENTITY_MAP,
        entity_prefix="pve",
    ),
    # Proxmox API.
    QuerySpec(
        "pve_cpu_usage_ratio",
        "pve_cpu_usage_ratio",
        "pve",
        ("id",),
        ("id", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_memory_usage_bytes",
        "pve_memory_usage_bytes",
        "pve",
        ("id",),
        ("id", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_memory_size_bytes",
        "pve_memory_size_bytes",
        "pve",
        ("id",),
        ("id", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_disk_usage_bytes",
        "pve_disk_usage_bytes",
        "pve",
        ("id",),
        ("id", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_disk_size_bytes",
        "pve_disk_size_bytes",
        "pve",
        ("id",),
        ("id", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_uptime_seconds",
        "pve_uptime_seconds",
        "pve",
        ("id",),
        ("id", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_guest_info",
        "pve_guest_info",
        "pve",
        ("id",),
        ("id", "name", "type", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_not_backed_up_total",
        "pve_not_backed_up_total",
        "pve",
        ("id",),
        ("id", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_ha_state",
        "pve_ha_state",
        "pve",
        ("id",),
        ("id", "state", "node"),
        entity_map={"pve-exporter:9221": "pve"},
        entity_prefix="pve",
        entity_sep="/",
        entity_first=True,
    ),
    QuerySpec(
        "pve_fan_duty_percent",
        "pve_fan_duty_percent",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "pve_fan_cpu_celsius",
        "pve_fan_cpu_celsius",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "pve_fan_disk_celsius",
        "pve_fan_disk_celsius",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "pve_fan_max_hdd_celsius",
        "pve_fan_max_hdd_celsius",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    QuerySpec(
        "pve_fan_controller_errors_total",
        "pve_fan_controller_errors_total",
        "host",
        ("instance",),
        ("instance",),
        HOST_ENTITY_MAP,
    ),
    # Prometheus target health is part of the dataset, not just an alert input.
    QuerySpec(
        "up",
        "up",
        "target",
        ("job", "instance"),
        ("job", "instance"),
    ),
    QuerySpec(
        "scrape_duration_seconds",
        "scrape_duration_seconds",
        "target",
        ("job", "instance"),
        ("job", "instance"),
    ),
    QuerySpec(
        "scrape_samples_scraped",
        "scrape_samples_scraped",
        "target",
        ("job", "instance"),
        ("job", "instance"),
    ),
)


def resolve_entity(spec: QuerySpec, labels: dict[str, str]) -> tuple[str, str]:
    """Return (entity_type, stable entity_id) for one Prometheus sample."""
    values: list[str] = []
    for label in spec.entity_labels:
        value = labels.get(label)
        if value:
            values.append(spec.entity_map.get(value, value))
    if spec.entity_first:
        values = values[:1]
    if not values:
        values = [labels.get("instance") or labels.get("job") or "unknown"]
    joined = spec.entity_sep.join(values)
    if spec.entity_prefix:
        return spec.entity_type, f"{spec.entity_prefix}{spec.entity_sep}{joined}"
    return spec.entity_type, joined


def selected_labels(spec: QuerySpec, labels: dict[str, str]) -> dict[str, str]:
    return {key: labels[key] for key in spec.keep_labels if key in labels}
