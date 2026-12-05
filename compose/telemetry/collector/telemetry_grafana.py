"""Grafana alert-state poller.

Grafana keeps the current alert state but not a durable firing/resolved
history. Polling the Alertmanager-compatible API and diffing the result gives
the collector an append-only event stream without changing the alert path.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from telemetry_config import GRAFANA_PASSWORD, GRAFANA_URL, GRAFANA_USER
from telemetry_db import Database, iso

LOG = logging.getLogger("telemetry.grafana")
ALERT_PATH = "/api/alertmanager/grafana/api/v2/alerts"
RULES_PATH = "/api/v1/provisioning/alert-rules"


def _headers() -> dict[str, str]:
    credentials = f"{GRAFANA_USER}:{GRAFANA_PASSWORD}".encode()
    return {
        "Accept": "application/json",
        "Authorization": "Basic " + base64.b64encode(credentials).decode(),
    }


def _get_json(path: str) -> Any:
    request = urllib.request.Request(GRAFANA_URL + path, headers=_headers())
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def alert_fingerprint(alert: dict[str, Any]) -> str:
    value = alert.get("fingerprint")
    if value:
        return str(value)
    labels = json.dumps(alert.get("labels") or {}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(labels.encode()).hexdigest()[:16]


def alert_state(alert: dict[str, Any]) -> str:
    status = alert.get("status")
    if isinstance(status, dict):
        return str(status.get("state") or "active")
    return str(alert.get("state") or "active")


def _event_for(alert: dict[str, Any], kind: str, status: str, ts_utc: str) -> dict[str, Any]:
    labels = {str(k): str(v) for k, v in (alert.get("labels") or {}).items()}
    annotations = {str(k): str(v) for k, v in (alert.get("annotations") or {}).items()}
    return {
        "ts_utc": ts_utc,
        "source": "grafana",
        "kind": kind,
        "entity_type": "alert",
        "entity_id": labels.get("instance") or labels.get("component") or "global",
        "severity": labels.get("severity"),
        "status": status,
        "fingerprint": alert_fingerprint(alert),
        "title": labels.get("alertname"),
        "message": annotations.get("summary") or annotations.get("description"),
        "payload": alert,
        "labels": labels,
    }


def webhook_events(payload: dict[str, Any], ts_utc: str) -> list[dict[str, Any]]:
    """Convert an Alertmanager-compatible Grafana webhook into events."""
    alerts = payload.get("alerts")
    if not isinstance(alerts, list):
        return []
    events: list[dict[str, Any]] = []
    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        status = str(alert.get("status") or payload.get("status") or "firing")
        kind = "alert_resolved" if status == "resolved" else "alert_firing"
        events.append(_event_for(alert, kind, status, ts_utc))
    return events


def diff_alerts(
    previous: dict[str, dict[str, Any]],
    current: list[dict[str, Any]],
    ts_utc: str,
) -> list[dict[str, Any]]:
    """Return events for firing, state changes and resolutions."""
    events: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for alert in current:
        fingerprint = alert_fingerprint(alert)
        seen[fingerprint] = alert
        state = alert_state(alert)
        old = previous.get(fingerprint)
        if old is None:
            events.append(_event_for(alert, "alert_firing", state, ts_utc))
        elif alert_state(old) != state:
            events.append(_event_for(alert, "alert_state_changed", state, ts_utc))
    for fingerprint, alert in previous.items():
        if fingerprint not in seen:
            events.append(_event_for(alert, "alert_resolved", "resolved", ts_utc))
    return events


class GrafanaPoller:
    def __init__(self, db: Database):
        self.db = db
        self._active: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._last_success: float | None = None
        self._last_error: str | None = None
        self._last_rules_fetch: float = 0.0

    def active_alerts(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._active.values())

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "last_success": self._last_success,
                "last_error": self._last_error,
                "active": len(self._active),
            }

    def poll_once(self) -> int:
        if not GRAFANA_PASSWORD:
            self._last_error = "GRAFANA_PASSWORD is not set"
            return 0
        try:
            alerts = _get_json(ALERT_PATH)
            if not isinstance(alerts, list):
                raise ValueError("unexpected Grafana alerts response")
            ts_utc = iso()
            with self._lock:
                events = diff_alerts(self._active, alerts, ts_utc)
                self._active = {alert_fingerprint(alert): alert for alert in alerts}
            inserted = 0
            for event in events:
                last_status = self.db.last_event_status(event["fingerprint"])
                if last_status == event["status"]:
                    continue
                self.db.insert_event(**event)
                inserted += 1
            self._last_success = time.time()
            self._last_error = None
            self.db.set_state("job:grafana_alerts:last_success", iso())
            self.db.set_state("job:grafana_alerts:active", len(self._active))
            self._poll_rules()
            return inserted
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            self._last_error = str(error)
            self.db.set_state("job:grafana_alerts:last_error", iso())
            LOG.warning("Grafana alert poll failed: %s", error)
            return 0

    def _poll_rules(self) -> None:
        now = time.time()
        if now - self._last_rules_fetch < 86400:
            return
        try:
            rules = _get_json(RULES_PATH)
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            LOG.warning("Grafana rule snapshot failed: %s", error)
            return
        self._last_rules_fetch = now
        self.db.insert_event(
            source="grafana",
            kind="alert_rules_snapshot",
            entity_type="alerting",
            entity_id="grafana",
            status="snapshot",
            title="Grafana alert rules snapshot",
            payload=rules,
        )
