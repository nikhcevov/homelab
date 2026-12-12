#!/usr/bin/env python3
"""Maintain the rolling "Container deployment pending" issue.

The issue body is the single source of pending container deploys. A merge to
`main` adds the changed stacks, a successful deploy removes its stacks, and
every write rewrites the body in place, so the list never accumulates stale
entries. The structured state is an HTML comment in the body; the visible part
is rendered from it.

Commands (used by `.github/workflows/detect-pending-deploys.yml`,
`deploy-command.yml` and `deploy-docker.yml`):

    record --before SHA --after SHA   add stacks changed by a push
    resolve --stacks media,immich     drop deployed stacks, close when empty

`GITHUB_REPOSITORY`/`GITHUB_SERVER_URL` and `GH_TOKEN` are used when set; the
issue lives in the current repository.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

TITLE = "Container deployment pending"
STATE_PATTERN = re.compile(r"<!-- pending-deploys (?P<state>\{.*?\}) -->", re.DOTALL)
IMAGE_LINE = re.compile(r"^\+\s*image:\s*[\"']?(?P<ref>[^\"'\s]+)[\"']?\s*$")
COMPOSE_PATH = re.compile(r"^compose/(?P<stack>[^/]+)/(?P<file>.+)$")
SHORT_DIGEST = 12

INTRO = (
    "Deploy with `/deploy <stacks>`. A successful deploy removes its stacks and closes\n"
    "the issue when nothing is left. Record a manual deploy from the controller with\n"
    "`/deployed <stacks>`; closing the issue acknowledges the whole list."
)


def image_key(ref: str) -> str:
    """Return the image repository, dropping the tag and digest."""
    name = ref.split("@", 1)[0]
    if name.rfind(":") > name.rfind("/"):
        name = name.rsplit(":", 1)[0]
    return name


def short_ref(ref: str) -> str:
    """Abbreviate the digest so the table stays readable."""
    base, separator, digest = ref.partition("@sha256:")
    if not separator or len(digest) <= SHORT_DIGEST:
        return ref
    return f"{base}@sha256:{digest[:SHORT_DIGEST]}…"


def changed_images(diff: str) -> list[str]:
    """Extract added `image:` references, keeping one entry per repository."""
    refs: dict[str, str] = {}
    for line in diff.splitlines():
        match = IMAGE_LINE.match(line)
        if match:
            ref = match.group("ref")
            refs[image_key(ref)] = ref
    return [refs[key] for key in sorted(refs)]


def parse_state(body: str) -> dict[str, dict]:
    """Read the stack map from the hidden state comment."""
    match = STATE_PATTERN.search(body or "")
    if not match:
        return {}
    try:
        state = json.loads(match.group("state"))
    except json.JSONDecodeError:
        return {}
    stacks = state.get("stacks") if isinstance(state, dict) else None
    return stacks if isinstance(stacks, dict) else {}


def merge_updates(current: dict[str, dict], updates: dict[str, list[str]], sha: str, at: str) -> dict[str, dict]:
    """Add or refresh stack entries, preferring the newest reference per image."""
    merged = {stack: dict(entry) for stack, entry in current.items()}
    for stack, refs in updates.items():
        entry = merged.setdefault(stack, {"images": []})
        images = {image_key(ref): ref for ref in entry.get("images", [])}
        for ref in refs:
            images[image_key(ref)] = ref
        entry["images"] = [images[key] for key in sorted(images)]
        entry["sha"] = sha
        entry["at"] = at
    return merged


def remove_stacks(current: dict[str, dict], stacks: list[str]) -> dict[str, dict]:
    removed = set(stacks)
    return {stack: entry for stack, entry in current.items() if stack not in removed}


def render_body(stacks: dict[str, dict], server_url: str = "", repo: str = "") -> str:
    state = json.dumps({"stacks": stacks}, sort_keys=True, separators=(",", ":"))
    lines = [f"<!-- pending-deploys {state} -->", ""]
    if not stacks:
        lines.append("Nothing is pending: every stack on `main` is deployed.")
        return "\n".join(lines) + "\n"
    lines += [INTRO, "", "| Stack | Pending images | Last change |", "| --- | --- | --- |"]
    for stack in sorted(stacks):
        entry = stacks[stack]
        images = entry.get("images") or []
        cell = "<br>".join(f"`{short_ref(ref)}`" for ref in images) or "_config changed_"
        sha = str(entry.get("sha", ""))
        short = sha[:7]
        commit = f"[`{short}`]({server_url}/{repo}/commit/{sha})" if server_url and repo and sha else f"`{short}`"
        lines.append(f"| `{stack}` | {cell} | {commit} {entry.get('at', '')} |")
    lines += ["", f"`/deploy {','.join(sorted(stacks))}`"]
    return "\n".join(lines) + "\n"


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if result.returncode:
        raise SystemExit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def split_compose_path(path: str) -> tuple[str, str] | None:
    """Return (stack, relative file) for a file under `compose/<stack>/`."""
    match = COMPOSE_PATH.match(path)
    if not match:
        return None
    return match.group("stack"), match.group("file")


def collect_updates(before: str, after: str) -> dict[str, list[str]]:
    """Map every changed stack directory to the image references it adds.

    Any file under `compose/<stack>/` is deployable: compose.yaml, `.env.j2`,
    Caddyfiles and other code-owned extensions are copied or rendered by the
    role. Images are read from compose.yaml only.
    """
    updates: dict[str, list[str]] = {}
    for path in git("diff", "--name-only", before, after, "--", "compose").splitlines():
        split = split_compose_path(path)
        if split is None:
            continue
        stack, name = split
        refs = updates.setdefault(stack, [])
        if name != "compose.yaml":
            continue
        diff = git("diff", "--unified=0", before, after, "--", path)
        for ref in changed_images(diff):
            if ref not in refs:
                refs.append(ref)
    return updates


def gh(*args: str) -> str:
    result = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if result.returncode:
        raise SystemExit(f"gh {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def repo_slug() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo:
        raise SystemExit("GITHUB_REPOSITORY is required")
    return repo


def server_url() -> str:
    return os.environ.get("GITHUB_SERVER_URL", "")


def find_issue(repo: str) -> dict | None:
    output = gh("issue", "list", "--repo", repo, "--state", "all", "--limit", "50", "--json", "number,title,state,body")
    for issue in json.loads(output):
        if issue["title"] == TITLE:
            return issue
    return None


def write_issue(repo: str, number: int | None, body: str, state: str) -> int:
    payload = {"title": TITLE, "body": body} if number is None else {"body": body, "state": state}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
        json.dump(payload, handle)
        path = handle.name
    try:
        if number is None:
            created = gh("api", "-X", "POST", f"repos/{repo}/issues", "--input", path)
            return json.loads(created)["number"]
        gh("api", "-X", "PATCH", f"repos/{repo}/issues/{number}", "--input", path)
        return number
    finally:
        Path(path).unlink(missing_ok=True)


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


def issue_is_closed(issue: dict) -> bool:
    """`gh` reports issue state as an uppercase enum."""
    return str(issue.get("state", "")).lower() == "closed"


def record(before: str, after: str) -> None:
    repo = repo_slug()
    updates = collect_updates(before, after)
    if not updates:
        print("No compose stack changed; pending list untouched.")
        return
    issue = find_issue(repo)
    if issue is None or issue_is_closed(issue):
        # Closing the issue acknowledges the list; a new merge starts it afresh.
        current: dict[str, dict] = {}
    else:
        current = parse_state(issue["body"])
    stacks = merge_updates(current, updates, after, now())
    number = write_issue(repo, issue["number"] if issue else None, render_body(stacks, server_url(), repo), "open")
    print(f"Issue #{number}: pending {', '.join(sorted(stacks))}")


def resolve(stacks: list[str]) -> None:
    repo = repo_slug()
    issue = find_issue(repo)
    if issue is None or issue_is_closed(issue):
        print("No open pending issue; nothing to remove.")
        return
    remaining = remove_stacks(parse_state(issue["body"]), stacks)
    state = "closed" if not remaining else "open"
    write_issue(repo, issue["number"], render_body(remaining, server_url(), repo), state)
    if remaining:
        print(f"Issue #{issue['number']}: pending {', '.join(sorted(remaining))}")
    else:
        print(f"Issue #{issue['number']}: nothing pending, closed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    record_parser = commands.add_parser("record", help="add stacks changed by a push")
    record_parser.add_argument("--before", required=True)
    record_parser.add_argument("--after", required=True)
    resolve_parser = commands.add_parser("resolve", help="remove deployed stacks")
    resolve_parser.add_argument("--stacks", required=True, help="comma-separated stack names")
    args = parser.parse_args()
    if args.command == "record":
        record(args.before, args.after)
    else:
        stacks = [name.strip() for name in args.stacks.split(",") if name.strip()]
        if not stacks:
            parser.error("--stacks is empty")
        resolve(stacks)


if __name__ == "__main__":
    main()
