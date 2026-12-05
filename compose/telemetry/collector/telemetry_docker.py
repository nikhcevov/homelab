"""Docker event stream and topology snapshots through the socket proxy."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from telemetry_config import DOCKER_PROXY_URL
from telemetry_db import Database, iso

LOG = logging.getLogger("telemetry.docker")
SKIP_ACTIONS = {"exec_create", "exec_start", "exec_die", "exec_detach"}


def docker_get(path: str, timeout: int = 20) -> Any:
    with urllib.request.urlopen(f"{DOCKER_PROXY_URL}{path}", timeout=timeout) as response:
        return json.load(response)


def _event_time(event: dict[str, Any]) -> str:
    nanos = event.get("timeNano")
    if nanos:
        return datetime.fromtimestamp(int(nanos) / 1_000_000_000, timezone.utc).isoformat(
            timespec="seconds"
        )
    return datetime.fromtimestamp(int(event.get("time") or time.time()), timezone.utc).isoformat(
        timespec="seconds"
    )


def normalize_event(event: dict[str, Any]) -> dict[str, Any] | None:
    event_type = str(event.get("Type") or "")
    action = str(event.get("Action") or "")
    if not event_type or not action or action in SKIP_ACTIONS:
        return None
    if action.startswith("exec_"):
        return None
    attributes = {str(k): str(v) for k, v in ((event.get("Actor") or {}).get("Attributes") or {}).items()}
    actor_id = str((event.get("Actor") or {}).get("ID") or "")
    name = attributes.get("name") or actor_id[:12] or "unknown"
    state = ""
    base_action = action
    if action.startswith("health_status:"):
        base_action = "health_status"
        state = action.split(":", 1)[1].strip()
    kind = f"{event_type}_{base_action}"
    if state:
        kind = f"{event_type}_health_{state}"
    severity = None
    if base_action in {"die", "oom", "kill"} or state == "unhealthy":
        severity = "warning"
    if event_type == "image":
        entity_type, entity_id = "image", f"docker-1:{name}"
    else:
        entity_type = "container"
        project = attributes.get("com.docker.compose.project")
        service = attributes.get("com.docker.compose.service")
        if project and service:
            entity_id = f"docker-1/{project}/{service}"
        else:
            entity_id = f"docker-1/{name}"
    return {
        "ts_utc": _event_time(event),
        "source": "docker",
        "kind": kind,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "severity": severity,
        "status": action,
        "fingerprint": f"docker:{event_type}:{actor_id}:{action}",
        "title": f"Docker {event_type} {action}",
        "message": attributes.get("name") or actor_id[:12],
        "payload": event,
        "labels": attributes,
    }


def stream_events(db: Database, stop: threading.Event, status: dict[str, Any]) -> None:
    filters = urllib.parse.urlencode({"filters": json.dumps({"type": ["container", "image"]})})
    url = f"{DOCKER_PROXY_URL}/events?{filters}"
    backoff = 1
    while not stop.is_set():
        try:
            with urllib.request.urlopen(url, timeout=300) as response:
                status["connected"] = True
                status["last_error"] = None
                backoff = 1
                for line in response:
                    if stop.is_set():
                        return
                    if not line.strip():
                        continue
                    try:
                        event = normalize_event(json.loads(line))
                    except json.JSONDecodeError:
                        continue
                    if event is None:
                        continue
                    try:
                        db.insert_event(**event)
                    except Exception as error:  # logging must not kill the stream
                        LOG.warning("failed to store Docker event: %s", error)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            status["connected"] = False
            status["last_error"] = str(error)
            LOG.warning("Docker event stream disconnected: %s", error)
            stop.wait(backoff)
            backoff = min(backoff * 2, 60)


def snapshot_topology(db: Database) -> int:
    ts_utc = iso()
    rows: list[dict[str, Any]] = []
    containers = docker_get("/containers/json?all=1")
    for container in containers:
        labels = {str(k): str(v) for k, v in (container.get("Labels") or {}).items()}
        names = container.get("Names") or ["unknown"]
        name = str(names[0]).lstrip("/")
        project = labels.get("com.docker.compose.project")
        service = labels.get("com.docker.compose.service")
        entity_id = f"docker-1/{project}/{service}" if project and service else f"docker-1/{name}"
        networks = {
            key: {
                "ip": (value or {}).get("IPAddress"),
                "aliases": (value or {}).get("Aliases") or [],
            }
            for key, value in ((container.get("NetworkSettings") or {}).get("Networks") or {}).items()
        }
        mounts = [
            {
                "type": mount.get("Type"),
                "source": mount.get("Source"),
                "destination": mount.get("Destination"),
                "rw": mount.get("RW"),
            }
            for mount in container.get("Mounts") or []
        ]
        rows.append(
            {
                "entity_type": "container",
                "entity_id": entity_id,
                "parent_id": "docker-1",
                "attrs": {
                    "name": name,
                    "image": container.get("Image"),
                    "image_id": container.get("ImageID"),
                    "state": container.get("State"),
                    "status": container.get("Status"),
                    "created": container.get("Created"),
                    "compose_project": project,
                    "compose_service": service,
                    "labels": {
                        key: value
                        for key, value in labels.items()
                        if not key.startswith("org.opencontainers.image.")
                    },
                    "ports": container.get("Ports") or [],
                    "mounts": mounts,
                    "networks": networks,
                },
            }
        )
    rows.append(
        {
            "entity_type": "host",
            "entity_id": "docker-1",
            "parent_id": "pve",
            "attrs": {"role": "docker", "containers": len(containers)},
        }
    )
    db.insert_topology(ts_utc, rows)
    db.set_state("job:topology:last_success", ts_utc)
    db.set_state("job:topology:last_rows", len(rows))
    return len(rows)
