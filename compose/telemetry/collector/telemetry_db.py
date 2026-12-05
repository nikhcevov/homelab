"""SQLite event store for the telemetry collector."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import sqlite3
import threading
from typing import Any, Iterable


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(ts: datetime | None = None) -> str:
    return (ts or utc_now()).astimezone(timezone.utc).isoformat(timespec="seconds")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    entity_type TEXT,
    entity_id TEXT,
    severity TEXT,
    status TEXT,
    fingerprint TEXT,
    title TEXT,
    message TEXT,
    payload_json TEXT,
    labels_json TEXT,
    incident_id TEXT,
    schema_version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts_utc);
CREATE INDEX IF NOT EXISTS events_fingerprint ON events(fingerprint, ts_utc);
CREATE INDEX IF NOT EXISTS events_entity ON events(entity_type, entity_id, ts_utc);
CREATE INDEX IF NOT EXISTS events_source_kind ON events(source, kind);

CREATE TABLE IF NOT EXISTS alert_feedback (
    fingerprint TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    note TEXT,
    root_cause TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY,
    started_at TEXT,
    ended_at TEXT,
    severity TEXT,
    title TEXT,
    summary TEXT,
    root_cause TEXT,
    actions TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deployments (
    id TEXT PRIMARY KEY,
    started_at TEXT,
    ended_at TEXT,
    playbook TEXT,
    hosts_json TEXT,
    tags_json TEXT,
    git_sha TEXT,
    operator TEXT,
    status TEXT,
    changed_json TEXT,
    failed_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topology (
    ts_utc TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    parent_id TEXT,
    attrs_json TEXT NOT NULL,
    PRIMARY KEY (ts_utc, entity_type, entity_id)
);

CREATE TABLE IF NOT EXISTS collector_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str):
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES('schema_version', '1') "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def execute(self, sql: str, parameters: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cursor = self._conn.execute(sql, tuple(parameters))
            self._conn.commit()
            return cursor

    def executemany(self, sql: str, parameters: Iterable[Iterable[Any]]) -> None:
        with self._lock:
            self._conn.executemany(sql, parameters)
            self._conn.commit()

    def query(self, sql: str, parameters: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, tuple(parameters)).fetchall())

    def query_one(self, sql: str, parameters: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, tuple(parameters)).fetchone()

    def insert_event(
        self,
        *,
        source: str,
        kind: str,
        ts_utc: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        fingerprint: str | None = None,
        title: str | None = None,
        message: str | None = None,
        payload: Any = None,
        labels: Any = None,
        incident_id: str | None = None,
    ) -> int:
        payload_json = payload if isinstance(payload, str) else json_dumps(payload or {})
        labels_json = labels if isinstance(labels, str) else json_dumps(labels or {})
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT INTO events(
                    ts_utc, source, kind, entity_type, entity_id, severity, status,
                    fingerprint, title, message, payload_json, labels_json,
                    incident_id, schema_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    ts_utc or iso(),
                    source,
                    kind,
                    entity_type,
                    entity_id,
                    severity,
                    status,
                    fingerprint,
                    title,
                    message,
                    payload_json,
                    labels_json,
                    incident_id,
                ),
            )
            self._conn.commit()
            return int(cursor.lastrowid)

    def last_event_status(self, fingerprint: str) -> str | None:
        row = self.query_one(
            "SELECT status FROM events WHERE fingerprint = ? ORDER BY id DESC LIMIT 1",
            (fingerprint,),
        )
        return row["status"] if row else None

    def upsert_feedback(
        self,
        fingerprint: str,
        label: str,
        note: str = "",
        root_cause: str = "",
    ) -> None:
        self.execute(
            """
            INSERT INTO alert_feedback(fingerprint, label, note, root_cause, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(fingerprint) DO UPDATE SET
                label=excluded.label,
                note=excluded.note,
                root_cause=excluded.root_cause,
                updated_at=excluded.updated_at
            """,
            (fingerprint, label, note, root_cause, iso()),
        )

    def get_feedback(self, fingerprint: str) -> dict[str, Any] | None:
        row = self.query_one("SELECT * FROM alert_feedback WHERE fingerprint = ?", (fingerprint,))
        return dict(row) if row else None

    def upsert_incident(self, incident: dict[str, Any]) -> None:
        self.execute(
            """
            INSERT INTO incidents(id, started_at, ended_at, severity, title, summary,
                                  root_cause, actions, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                started_at=excluded.started_at,
                ended_at=excluded.ended_at,
                severity=excluded.severity,
                title=excluded.title,
                summary=excluded.summary,
                root_cause=excluded.root_cause,
                actions=excluded.actions
            """,
            (
                incident["id"],
                incident.get("started_at"),
                incident.get("ended_at"),
                incident.get("severity"),
                incident.get("title"),
                incident.get("summary"),
                incident.get("root_cause"),
                incident.get("actions"),
                iso(),
            ),
        )

    def upsert_deployment(self, deployment: dict[str, Any]) -> None:
        self.execute(
            """
            INSERT INTO deployments(id, started_at, ended_at, playbook, hosts_json,
                                    tags_json, git_sha, operator, status, changed_json,
                                    failed_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                ended_at=excluded.ended_at,
                status=excluded.status,
                changed_json=excluded.changed_json,
                failed_json=excluded.failed_json
            """,
            (
                deployment["id"],
                deployment.get("started_at"),
                deployment.get("ended_at"),
                deployment.get("playbook"),
                json_dumps(deployment.get("hosts", [])),
                json_dumps(deployment.get("tags", [])),
                deployment.get("git_sha"),
                deployment.get("operator"),
                deployment.get("status"),
                json_dumps(deployment.get("changed", [])),
                json_dumps(deployment.get("failed", [])),
                iso(),
            ),
        )

    def set_state(self, key: str, value: str | int | float) -> None:
        self.execute(
            """
            INSERT INTO collector_state(key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (key, str(value), iso()),
        )

    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self.query_one("SELECT value FROM collector_state WHERE key = ?", (key,))
        return row["value"] if row else default

    def get_state_float(self, key: str) -> float | None:
        value = self.get_state(key)
        if value is None:
            return None
        try:
            return float(value)
        except ValueError:
            return None

    def insert_topology(self, ts_utc: str, rows: Iterable[dict[str, Any]]) -> None:
        payload = [
            (
                ts_utc,
                row["entity_type"],
                row["entity_id"],
                row.get("parent_id"),
                json_dumps(row.get("attrs", {})),
            )
            for row in rows
        ]
        self.executemany(
            "INSERT OR REPLACE INTO topology(ts_utc, entity_type, entity_id, parent_id, attrs_json) "
            "VALUES (?, ?, ?, ?, ?)",
            payload,
        )

    def event_counts(self) -> list[sqlite3.Row]:
        return self.query(
            "SELECT source, kind, COUNT(*) AS count FROM events GROUP BY source, kind ORDER BY count DESC"
        )

    def feedback_counts(self) -> list[sqlite3.Row]:
        return self.query(
            "SELECT label, COUNT(*) AS count FROM alert_feedback GROUP BY label ORDER BY count DESC"
        )

    def recent_alerts(self, limit: int = 30) -> list[sqlite3.Row]:
        return self.query(
            """
            SELECT ts_utc, status, severity, entity_type, entity_id, fingerprint,
                   title, message
            FROM events
            WHERE source = 'grafana'
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(1, min(limit, 500)),),
        )

    def delete_topology_before(self, cutoff: str) -> None:
        self.execute("DELETE FROM topology WHERE ts_utc < ?", (cutoff,))

    def optimize(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA optimize")
            self._conn.commit()

    def size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                total += os.path.getsize(self.path + suffix)
            except OSError:
                pass
        return total
