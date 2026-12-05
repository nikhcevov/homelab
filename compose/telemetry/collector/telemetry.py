#!/usr/bin/env python3
"""Passive telemetry collector for the homelab.

The collector reads Prometheus, Grafana and the Docker API. It never writes to
those systems and is deliberately outside the alert delivery path.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import signal
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from telemetry_archive import archive_once, backfill
from telemetry_config import (
    ALERT_POLL_SECONDS,
    ARCHIVE_INTERVAL_SECONDS,
    DATA_DIR,
    GRAFANA_POLL_ENABLED,
    HTTP_LISTEN,
    HTTP_PORT,
    LOG_LEVEL,
    METRICS_RETENTION_DAYS,
    TELEMETRY_TOKEN,
    TOPOLOGY_INTERVAL_SECONDS,
)
from telemetry_db import Database, iso
from telemetry_docker import snapshot_topology, stream_events
from telemetry_grafana import GrafanaPoller, webhook_events

APP_VERSION = "0.1.0"
LOG = logging.getLogger("telemetry")


def _timestamp_state(db: Database, key: str) -> float:
    value = db.get_state(key)
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def metrics_text(db: Database, poller: GrafanaPoller, archive_status: dict[str, Any], docker_status: dict[str, Any]) -> str:
    lines = [
        "# HELP telemetry_up Collector process is running.",
        "# TYPE telemetry_up gauge",
        "telemetry_up 1",
        f'telemetry_build_info{{version="{APP_VERSION}"}} 1',
        f"telemetry_db_size_bytes {db.size_bytes()}",
        f"telemetry_active_alerts {len(poller.active_alerts())}",
        f'telemetry_docker_connected {1 if docker_status.get("connected") else 0}',
    ]
    for job, key in (
        ("archive", "job:archive:last_success"),
        ("grafana_alerts", "job:grafana_alerts:last_success"),
        ("topology", "job:topology:last_success"),
    ):
        lines.append(
            f'telemetry_last_success_timestamp_seconds{{job="{job}"}} {_timestamp_state(db, key):.0f}'
        )
    last_error = _timestamp_state(db, "job:archive:last_error")
    lines.append(f'telemetry_last_error_timestamp_seconds{{job="archive"}} {last_error:.0f}')
    rows = db.get_state("job:archive:last_rows", "0") or "0"
    try:
        rows_value = int(rows)
    except ValueError:
        rows_value = 0
    lines.append(f"telemetry_archive_last_rows {rows_value}")
    last_archive = _timestamp_state(db, "job:archive:last_success")
    archive_lag = max(0.0, time.time() - last_archive) if last_archive else 0.0
    lines.append(f"telemetry_archive_lag_seconds {archive_lag:.0f}")
    for row in db.event_counts():
        source = _escape_label(str(row["source"]))
        kind = _escape_label(str(row["kind"]))
        lines.append(f'telemetry_events_total{{source="{source}",kind="{kind}"}} {row["count"]}')
    for row in db.feedback_counts():
        label = _escape_label(str(row["label"]))
        lines.append(f'telemetry_feedback_total{{label="{label}"}} {row["count"]}')
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    server_version = "homelab-telemetry/" + APP_VERSION

    @property
    def app(self) -> "Application":
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.debug("%s - %s", self.address_string(), fmt % args)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: Any) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode() + b"\n", "application/json")

    def _authorized(self) -> bool:
        if not TELEMETRY_TOKEN:
            return True
        return self.headers.get("Authorization", "") == f"Bearer {TELEMETRY_TOKEN}"

    def _body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None
        if length <= 0 or length > 1_048_576:
            return None
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._json(200, self.app.health())
            return
        if parsed.path == "/metrics":
            body = metrics_text(
                self.app.db,
                self.app.poller,
                self.app.archive_status,
                self.app.docker_status,
            )
            self._send(200, body.encode(), "text/plain; version=0.0.4; charset=utf-8")
            return
        if parsed.path == "/alerts/active":
            self._json(200, self.app.poller.active_alerts())
            return
        if parsed.path == "/feedback":
            fingerprint = (parse_qs(parsed.query).get("fingerprint") or [""])[0]
            if not fingerprint:
                self._json(400, {"error": "fingerprint is required"})
                return
            feedback = self.app.db.get_feedback(fingerprint)
            if feedback is None:
                self._json(404, {"error": "not found"})
                return
            self._json(200, feedback)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/grafana/alerts" and not self._authorized():
            self._json(401, {"error": "unauthorized"})
            return
        payload = self._body()
        if payload is None:
            self._json(400, {"error": "a JSON object body is required"})
            return
        try:
            if parsed.path == "/grafana/alerts":
                inserted = 0
                for event in webhook_events(payload, iso()):
                    if self.app.db.last_event_status(event["fingerprint"]) == event["status"]:
                        continue
                    self.app.db.insert_event(**event)
                    inserted += 1
                self._json(200, {"received": inserted})
                return
            if parsed.path == "/events":
                source = str(payload.get("source") or "")
                kind = str(payload.get("kind") or "")
                if not source or not kind:
                    self._json(400, {"error": "source and kind are required"})
                    return
                event_id = self.app.db.insert_event(
                    source=source,
                    kind=kind,
                    ts_utc=payload.get("ts_utc"),
                    entity_type=payload.get("entity_type"),
                    entity_id=payload.get("entity_id"),
                    severity=payload.get("severity"),
                    status=payload.get("status"),
                    fingerprint=payload.get("fingerprint"),
                    title=payload.get("title"),
                    message=payload.get("message"),
                    payload=payload.get("payload") or payload,
                    labels=payload.get("labels"),
                    incident_id=payload.get("incident_id"),
                )
                self._json(201, {"id": event_id})
                return
            if parsed.path == "/feedback":
                fingerprint = str(payload.get("fingerprint") or "")
                label = str(payload.get("label") or "")
                if not fingerprint or label not in {"tp", "fp", "benign", "unknown"}:
                    self._json(400, {"error": "fingerprint and label (tp|fp|benign|unknown) are required"})
                    return
                self.app.db.upsert_feedback(
                    fingerprint,
                    label,
                    str(payload.get("note") or ""),
                    str(payload.get("root_cause") or ""),
                )
                self._json(200, {"ok": True})
                return
            if parsed.path == "/incidents":
                if not payload.get("id"):
                    self._json(400, {"error": "id is required"})
                    return
                self.app.db.upsert_incident(payload)
                self._json(200, {"ok": True})
                return
            if parsed.path == "/deployments":
                if not payload.get("id"):
                    self._json(400, {"error": "id is required"})
                    return
                self.app.db.upsert_deployment(payload)
                self._json(200, {"ok": True})
                return
        except Exception as error:  # return a useful error instead of a traceback
            LOG.warning("request %s failed: %s", parsed.path, error)
            self._json(500, {"error": str(error)})
            return
        self._json(404, {"error": "not found"})


class Application:
    def __init__(self, db: Database):
        self.db = db
        self.poller = GrafanaPoller(db)
        self.archive_status: dict[str, Any] = {}
        self.docker_status: dict[str, Any] = {"connected": False, "last_error": None}
        self.topology_status: dict[str, Any] = {}
        self.stop = threading.Event()

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "version": APP_VERSION,
            "db_bytes": self.db.size_bytes(),
            "active_alerts": len(self.poller.active_alerts()),
            "jobs": {
                "archive": self.archive_status,
                "grafana_alerts": {**self.poller.status(), "enabled": GRAFANA_POLL_ENABLED},
                "topology": self.topology_status,
                "docker": self.docker_status,
            },
            "state": {
                "archive_last_success": self.db.get_state("job:archive:last_success"),
                "grafana_last_success": self.db.get_state("job:grafana_alerts:last_success"),
                "topology_last_success": self.db.get_state("job:topology:last_success"),
            },
        }


def archive_loop(app: Application) -> None:
    while not app.stop.is_set():
        started = time.time()
        try:
            rows = archive_once(app.db)
            app.archive_status = {
                "last_success": iso(),
                "last_rows": rows,
                "last_duration_seconds": round(time.time() - started, 2),
                "last_error": None,
            }
        except Exception as error:
            app.archive_status = {
                "last_success": app.archive_status.get("last_success"),
                "last_rows": app.archive_status.get("last_rows", 0),
                "last_error": str(error),
            }
            LOG.warning("archive cycle failed: %s", error)
        app.stop.wait(ARCHIVE_INTERVAL_SECONDS)


def grafana_loop(app: Application) -> None:
    while not app.stop.is_set():
        app.poller.poll_once()
        app.stop.wait(ALERT_POLL_SECONDS)


def topology_loop(app: Application) -> None:
    while not app.stop.is_set():
        failed = False
        try:
            rows = snapshot_topology(app.db)
            app.topology_status = {"last_success": iso(), "last_rows": rows, "last_error": None}
        except Exception as error:
            failed = True
            app.topology_status = {"last_error": str(error)}
            LOG.warning("topology snapshot failed: %s", error)
        app.stop.wait(300 if failed else TOPOLOGY_INTERVAL_SECONDS)


def run_service() -> int:
    os.makedirs(DATA_DIR, exist_ok=True)
    db = Database(os.path.join(DATA_DIR, "telemetry.db"))
    app = Application(db)
    threads = [
        threading.Thread(target=archive_loop, args=(app,), name="archive", daemon=True),
        threading.Thread(target=topology_loop, args=(app,), name="topology", daemon=True),
        threading.Thread(
            target=stream_events,
            args=(db, app.stop, app.docker_status),
            name="docker-events",
            daemon=True,
        ),
    ]
    if GRAFANA_POLL_ENABLED:
        threads.append(
            threading.Thread(target=grafana_loop, args=(app,), name="grafana", daemon=True)
        )
    for thread in threads:
        thread.start()
    server = ThreadingHTTPServer((HTTP_LISTEN, HTTP_PORT), Handler)
    server.daemon_threads = True
    server.app = app  # type: ignore[attr-defined]

    def shutdown(_signum: int, _frame: Any) -> None:
        app.stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    LOG.info("telemetry collector listening on %s:%s", HTTP_LISTEN, HTTP_PORT)
    try:
        server.serve_forever()
    finally:
        app.stop.set()
        server.server_close()
        db.close()
    return 0


def cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-level", default=LOG_LEVEL)
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("serve", help="run the collector (default)")
    backfill_parser = subparsers.add_parser("backfill", help="archive historical Prometheus data")
    backfill_parser.add_argument("--days", type=int, default=30)
    label_parser = subparsers.add_parser("label", help="record human feedback for an alert fingerprint")
    label_parser.add_argument("--fingerprint", required=True)
    label_parser.add_argument("--label", required=True, choices=("tp", "fp", "benign", "unknown"))
    label_parser.add_argument("--note", default="")
    label_parser.add_argument("--root-cause", default="")
    alerts_parser = subparsers.add_parser("alerts", help="show recent Grafana alert events")
    alerts_parser.add_argument("--limit", type=int, default=30)
    subparsers.add_parser("topology", help="take a topology snapshot now")
    subparsers.add_parser("health", help="print the health payload")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(threadName)s %(message)s",
    )
    if args.command in (None, "serve"):
        return run_service()
    os.makedirs(DATA_DIR, exist_ok=True)
    db = Database(os.path.join(DATA_DIR, "telemetry.db"))
    try:
        if args.command == "backfill":
            print(json.dumps({"rows": backfill(db, args.days)}))
            return 0
        if args.command == "label":
            db.upsert_feedback(args.fingerprint, args.label, args.note, args.root_cause)
            print(json.dumps(db.get_feedback(args.fingerprint), ensure_ascii=False))
            return 0
        if args.command == "alerts":
            for row in db.recent_alerts(args.limit):
                print(
                    "\t".join(
                        str(row[key] if row[key] is not None else "")
                        for key in ("ts_utc", "status", "severity", "entity_id", "fingerprint", "title", "message")
                    )
                )
            return 0
        if args.command == "topology":
            print(json.dumps({"rows": snapshot_topology(db)}))
            return 0
        if args.command == "health":
            app = Application(db)
            print(json.dumps(app.health(), ensure_ascii=False))
            return 0
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
