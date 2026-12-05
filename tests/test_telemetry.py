from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import gzip
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compose/telemetry/collector"))

import telemetry_archive  # noqa: E402
from telemetry_config import QuerySpec, resolve_entity, selected_labels  # noqa: E402
from telemetry_db import Database, iso  # noqa: E402
from telemetry_docker import normalize_event  # noqa: E402
from telemetry_grafana import diff_alerts, webhook_events  # noqa: E402


class EntityResolutionTest(unittest.TestCase):
    def test_host_uses_the_explicit_instance_map(self) -> None:
        spec = QuerySpec(
            "node_load1",
            "node_load1",
            "host",
            ("instance",),
            ("instance",),
            {"10.77.0.1:9100": "pve"},
        )
        self.assertEqual(resolve_entity(spec, {"instance": "10.77.0.1:9100"}), ("host", "pve"))

    def test_filesystem_keeps_host_and_mountpoint(self) -> None:
        spec = QuerySpec(
            "fs",
            "fs",
            "filesystem",
            ("instance", "mountpoint"),
            ("mountpoint",),
            {"10.77.0.2:9100": "docker-1"},
        )
        entity = resolve_entity(
            spec, {"instance": "10.77.0.2:9100", "mountpoint": "/mnt/appdata"}
        )
        self.assertEqual(entity, ("filesystem", "docker-1:/mnt/appdata"))

    def test_container_uses_project_and_service(self) -> None:
        spec = QuerySpec(
            "cpu",
            "cpu",
            "container",
            ("compose_project", "name"),
            ("compose_project", "name"),
            entity_prefix="docker-1",
            entity_sep="/",
        )
        entity = resolve_entity(spec, {"compose_project": "immich", "name": "database"})
        self.assertEqual(entity, ("container", "docker-1/immich/database"))

    def test_pve_uses_the_first_available_identifier(self) -> None:
        spec = QuerySpec(
            "guest",
            "guest",
            "pve",
            ("id", "node"),
            ("id", "node"),
            entity_prefix="pve",
            entity_sep="/",
            entity_first=True,
        )
        self.assertEqual(resolve_entity(spec, {"node": "great-hornbill"}), ("pve", "pve/great-hornbill"))
        self.assertEqual(resolve_entity(spec, {"id": "qemu/100"}), ("pve", "pve/qemu/100"))

    def test_selected_labels_only_keeps_declared_fields(self) -> None:
        spec = QuerySpec("cpu", "cpu", "container", ("name",), ("name", "image"))
        self.assertEqual(selected_labels(spec, {"name": "web", "image": "x", "extra": "drop"}), {"name": "web", "image": "x"})


def alert(labels: dict[str, str], fingerprint: str, state: str = "active") -> dict:
    return {
        "labels": labels,
        "annotations": {"summary": "test"},
        "status": {"state": state},
        "fingerprint": fingerprint,
    }


class AlertDiffTest(unittest.TestCase):
    def test_new_alert_fires(self) -> None:
        events = diff_alerts({}, [alert({"alertname": "A", "severity": "warning"}, "fp1")], iso())
        self.assertEqual([event["kind"] for event in events], ["alert_firing"])
        self.assertEqual(events[0]["fingerprint"], "fp1")

    def test_unchanged_alert_does_not_duplicate(self) -> None:
        current = [alert({"alertname": "A"}, "fp1")]
        events = diff_alerts({"fp1": current[0]}, current, iso())
        self.assertEqual(events, [])

    def test_state_change_and_resolution_are_recorded(self) -> None:
        old = alert({"alertname": "A"}, "fp1", "active")
        current = alert({"alertname": "A"}, "fp1", "suppressed")
        self.assertEqual(
            [event["kind"] for event in diff_alerts({"fp1": old}, [current], iso())],
            ["alert_state_changed"],
        )
        resolved = diff_alerts({"fp1": current}, [], iso())
        self.assertEqual([event["kind"] for event in resolved], ["alert_resolved"])
        self.assertEqual(resolved[0]["status"], "resolved")


class GrafanaWebhookTest(unittest.TestCase):
    def test_webhook_firing_and_resolved_events(self) -> None:
        payload = {
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "fingerprint": "fp1",
                    "labels": {"alertname": "A", "severity": "warning", "instance": "pve"},
                    "annotations": {"summary": "test"},
                }
            ],
        }
        firing = webhook_events(payload, iso())
        self.assertEqual(len(firing), 1)
        self.assertEqual(firing[0]["kind"], "alert_firing")
        self.assertEqual(firing[0]["status"], "firing")
        self.assertEqual(firing[0]["entity_id"], "pve")
        payload["alerts"][0]["status"] = "resolved"
        resolved = webhook_events(payload, iso())
        self.assertEqual(resolved[0]["kind"], "alert_resolved")
        self.assertEqual(resolved[0]["status"], "resolved")


class DockerEventTest(unittest.TestCase):
    def test_container_die_is_normalized(self) -> None:
        event = normalize_event(
            {
                "Type": "container",
                "Action": "die",
                "Actor": {
                    "ID": "abc123",
                    "Attributes": {
                        "name": "paperless-webserver",
                        "com.docker.compose.project": "paperless",
                        "com.docker.compose.service": "webserver",
                    },
                },
                "timeNano": 1_700_000_000_000_000_000,
            }
        )
        assert event is not None
        self.assertEqual(event["kind"], "container_die")
        self.assertEqual(event["entity_type"], "container")
        self.assertEqual(event["entity_id"], "docker-1/paperless/webserver")
        self.assertEqual(event["severity"], "warning")

    def test_health_status_has_a_stable_kind(self) -> None:
        event = normalize_event(
            {
                "Type": "container",
                "Action": "health_status: unhealthy",
                "Actor": {"ID": "abc123", "Attributes": {"name": "sure-web"}},
                "time": 1_700_000_000,
            }
        )
        assert event is not None
        self.assertEqual(event["kind"], "container_health_unhealthy")
        self.assertEqual(event["entity_id"], "docker-1/sure-web")
        self.assertEqual(event["severity"], "warning")

    def test_exec_noise_is_ignored(self) -> None:
        self.assertIsNone(
            normalize_event(
                {"Type": "container", "Action": "exec_start: sh", "Actor": {"ID": "x", "Attributes": {}}}
            )
        )


class DatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix="telemetry-db-test-")
        self.addCleanup(self.directory.cleanup)
        self.db = Database(str(Path(self.directory.name) / "telemetry.db"))
        self.addCleanup(self.db.close)

    def test_event_feedback_and_topology_round_trip(self) -> None:
        event_id = self.db.insert_event(
            source="test",
            kind="test_event",
            entity_type="host",
            entity_id="pve",
            status="active",
            fingerprint="fp1",
            payload={"value": 1},
        )
        self.assertGreater(event_id, 0)
        self.assertEqual(self.db.last_event_status("fp1"), "active")
        self.db.upsert_feedback("fp1", "tp", "disk filled", "log growth")
        self.assertEqual(self.db.get_feedback("fp1")["label"], "tp")
        self.db.insert_topology(
            iso(),
            [{"entity_type": "host", "entity_id": "pve", "attrs": {"role": "pve"}}],
        )
        self.assertEqual(len(self.db.query("SELECT * FROM topology")), 1)
        self.assertTrue(self.db.event_counts())


class ArchiveWriterTest(unittest.TestCase):
    def test_rows_are_grouped_by_hour_and_readable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="telemetry-archive-test-") as directory:
            with mock.patch.object(telemetry_archive, "DATA_DIR", directory):
                rows = [
                    {
                        "ts": 1_700_000_000,
                        "entity_type": "host",
                        "entity_id": "pve",
                        "metric": "load1",
                        "value": "0.5",
                        "labels_json": '{"instance":"pve"}',
                    },
                    {
                        "ts": 1_700_003_600,
                        "entity_type": "host",
                        "entity_id": "pve",
                        "metric": "load1",
                        "value": "0.7",
                        "labels_json": '{"instance":"pve"}',
                    },
                ]
                self.assertEqual(telemetry_archive._write_rows(rows), 2)
                files = sorted(Path(directory).rglob("*.csv.gz"))
                self.assertEqual(len(files), 2)
                with gzip.open(files[0], "rt", encoding="utf-8", newline="") as handle:
                    parsed = list(csv.reader(handle))
                self.assertEqual(parsed[0], list(telemetry_archive.HEADER))
                self.assertEqual(parsed[1][2], "pve")
                self.assertEqual(parsed[1][3], "load1")

    def test_backfill_filter_avoids_overlapping_live_rows(self) -> None:
        with tempfile.TemporaryDirectory(prefix="telemetry-backfill-test-") as directory:
            with mock.patch.object(telemetry_archive, "DATA_DIR", directory), mock.patch.object(
                telemetry_archive,
                "query_range",
                return_value=iter(
                    [
                        {"ts": 100, "entity_type": "host", "entity_id": "pve", "metric": "m", "value": "1", "labels_json": "{}"},
                        {"ts": 900, "entity_type": "host", "entity_id": "pve", "metric": "m", "value": "2", "labels_json": "{}"},
                        {"ts": 1100, "entity_type": "host", "entity_id": "pve", "metric": "m", "value": "3", "labels_json": "{}"},
                    ]
                ),
            ):
                db = Database(str(Path(directory) / "telemetry.db"))
                try:
                    written = telemetry_archive._archive_spec(
                        db,
                        QuerySpec("m", "m", "host", ("instance",)),
                        0,
                        2000,
                        update_state=False,
                        before_ts=1000,
                    )
                finally:
                    db.close()
                self.assertEqual(written, 2)

    def test_cleanup_removes_only_expired_day_partitions(self) -> None:
        with tempfile.TemporaryDirectory(prefix="telemetry-cleanup-test-") as directory:
            with mock.patch.object(telemetry_archive, "DATA_DIR", directory):
                today = datetime.now(timezone.utc).date()
                old = Path(directory) / "metrics" / f"date={today - timedelta(days=20)}"
                fresh = Path(directory) / "metrics" / f"date={today}"
                old.mkdir(parents=True)
                fresh.mkdir(parents=True)
                db = Database(str(Path(directory) / "telemetry.db"))
                try:
                    removed = telemetry_archive.cleanup_old_metrics(db, retention_days=10)
                finally:
                    db.close()
                self.assertEqual(removed, 1)
                self.assertFalse(old.exists())
                self.assertTrue(fresh.exists())


if __name__ == "__main__":
    unittest.main()
