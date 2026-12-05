"""Prometheus -> CSV.gz archive with entity-aware labels."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import csv
import fcntl
import gzip
import json
import logging
import math
import os
import shutil
import time
from typing import Any, Iterator
import urllib.error
import urllib.parse
import urllib.request

from telemetry_config import (
    ARCHIVE_STEP_SECONDS,
    DATA_DIR,
    INITIAL_LOOKBACK_SECONDS,
    METRIC_QUERIES,
    METRICS_RETENTION_DAYS,
    PROMETHEUS_URL,
    QuerySpec,
    resolve_entity,
    selected_labels,
)
from telemetry_db import Database, iso

LOG = logging.getLogger("telemetry.archive")
HEADER = ("ts_utc", "entity_type", "entity_id", "metric", "value", "labels_json")
CHUNK_SECONDS = 6 * 3600
STEP_SECONDS = ARCHIVE_STEP_SECONDS


class PrometheusError(RuntimeError):
    pass


def _request_json(path: str, params: dict[str, str], timeout: int = 60) -> dict[str, Any]:
    url = f"{PROMETHEUS_URL}{path}?{urllib.parse.urlencode(params)}"
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            last_error = error
            time.sleep(1 + attempt)
            continue
        if payload.get("status") != "success":
            raise PrometheusError(payload.get("error") or "Prometheus query failed")
        return payload
    raise PrometheusError(f"Prometheus request failed: {last_error}")


def query_range(spec: QuerySpec, start: int, end: int) -> Iterator[dict[str, Any]]:
    payload = _request_json(
        "/api/v1/query_range",
        {"query": spec.query, "start": str(start), "end": str(end), "step": str(STEP_SECONDS)},
    )
    for series in payload["data"]["result"]:
        labels = {str(key): str(value) for key, value in (series.get("metric") or {}).items()}
        entity_type, entity_id = resolve_entity(spec, labels)
        labels_json = json.dumps(
            selected_labels(spec, labels),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        for timestamp, value in series.get("values") or []:
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            yield {
                "ts": int(float(timestamp)),
                "entity_type": entity_type,
                "entity_id": entity_id,
                "metric": spec.name,
                "value": "" if not math.isfinite(numeric) else repr(numeric),
                "labels_json": labels_json,
            }


@contextmanager
def archive_lock() -> Iterator[None]:
    path = os.path.join(DATA_DIR, ".metrics.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _write_rows(rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        stamp = datetime.fromtimestamp(row["ts"], timezone.utc)
        key = stamp.strftime("%Y-%m-%d/%H")
        grouped.setdefault(key, []).append(row)
    written = 0
    with archive_lock():
        for key, batch in grouped.items():
            directory = os.path.join(DATA_DIR, "metrics", "date=" + key[:10])
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "hour=" + key[11:] + ".csv.gz")
            is_new = not os.path.exists(path) or os.path.getsize(path) == 0
            with gzip.open(path, "at", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                if is_new:
                    writer.writerow(HEADER)
                for row in sorted(batch, key=lambda item: (item["ts"], item["metric"], item["entity_id"])):
                    stamp = datetime.fromtimestamp(row["ts"], timezone.utc).isoformat(timespec="seconds")
                    writer.writerow(
                        (
                            stamp,
                            row["entity_type"],
                            row["entity_id"],
                            row["metric"],
                            row["value"],
                            row["labels_json"],
                        )
                    )
            written += len(batch)
    return written


def _archive_spec(
    db: Database,
    spec: QuerySpec,
    start: int,
    end: int,
    *,
    update_state: bool = True,
    before_ts: int | None = None,
) -> int:
    key = f"archive:last_ts:{spec.name}"
    first_key = f"archive:first_ts:{spec.name}"
    state = db.get_state_float(key)
    if update_state and state is not None:
        start = max(start, int(state) - 120)
    total = 0
    cursor = start
    while cursor < end:
        chunk_end = min(cursor + CHUNK_SECONDS, end)
        rows = [
            row
            for row in query_range(spec, cursor, chunk_end)
            if (not update_state or row["ts"] > (state or 0))
            and (before_ts is None or row["ts"] < before_ts)
        ]
        if update_state:
            max_ts = max((row["ts"] for row in rows), default=chunk_end)
            next_state = max(int(state or 0), int(max_ts))
            db.set_state(key, next_state)
            state = float(next_state)
            if rows:
                min_ts = min(row["ts"] for row in rows)
                first = db.get_state_float(first_key)
                db.set_state(first_key, min(int(first), min_ts) if first else min_ts)
        total += _write_rows(rows)
        cursor = chunk_end
    return total


def cleanup_old_metrics(db: Database, retention_days: int = METRICS_RETENTION_DAYS) -> int:
    """Remove metric day partitions older than the retention window."""
    today = datetime.now(timezone.utc).date()
    if db.get_state("job:archive:last_cleanup") == today.isoformat():
        return 0
    root = os.path.join(DATA_DIR, "metrics")
    if not os.path.isdir(root):
        db.set_state("job:archive:last_cleanup", today.isoformat())
        return 0
    cutoff = today - timedelta(days=max(1, retention_days))
    removed = 0
    for entry in os.listdir(root):
        if not entry.startswith("date="):
            continue
        try:
            day = date.fromisoformat(entry[5:])
        except ValueError:
            continue
        if day < cutoff:
            shutil.rmtree(os.path.join(root, entry), ignore_errors=True)
            removed += 1
    db.set_state("job:archive:last_cleanup", today.isoformat())
    return removed


def archive_once(db: Database, *, lookback: int | None = None) -> int:
    now = int(time.time())
    lookback = lookback or INITIAL_LOOKBACK_SECONDS
    total = 0
    failed = 0
    try:
        for spec in METRIC_QUERIES:
            try:
                total += _archive_spec(db, spec, now - lookback, now)
            except Exception as error:  # one bad query must not stop the archive
                failed += 1
                LOG.warning("archive query %s failed: %s", spec.name, error)
                db.set_state("job:archive:last_error", iso())
        cleanup_old_metrics(db)
        db.set_state("job:archive:last_rows", total)
        if failed == 0:
            db.set_state("job:archive:last_success", iso())
    finally:
        db.optimize()
    return total


def backfill(db: Database, days: int) -> int:
    now = int(time.time())
    start = now - max(1, days) * 86400
    total = 0
    for spec in METRIC_QUERIES:
        first_key = f"archive:first_ts:{spec.name}"
        first = db.get_state_float(first_key)
        end = min(now, int(first)) if first else now
        if end <= start:
            continue
        LOG.info("backfilling %s from %s to %s", spec.name, iso(datetime.fromtimestamp(start, timezone.utc)), iso(datetime.fromtimestamp(end, timezone.utc)))
        try:
            current = db.get_state_float(f"archive:last_ts:{spec.name}") or 0
            total += _archive_spec(
                db,
                spec,
                start,
                end,
                update_state=False,
                before_ts=int(first) if first else None,
            )
            db.set_state(f"archive:last_ts:{spec.name}", max(int(current), end))
            db.set_state(first_key, min(int(first), start) if first else start)
        except Exception as error:
            LOG.warning("backfill query %s failed: %s", spec.name, error)
            db.set_state("job:archive:last_error", iso())
    db.set_state("job:archive:last_success", iso())
    db.set_state("job:archive:last_rows", total)
    return total
