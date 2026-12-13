"""Read historical evidence and keep rejected attempts out of the catalog."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterator
from pathlib import Path

from .atomic import write_json_atomic
from .observations import parse_time

_FILENAME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\dZ)(?:_attempt\d+)?")


def _filename_time(path: Path) -> dt.datetime | None:
    match = _FILENAME.fullmatch(path.stem)
    if match:
        try:
            return dt.datetime.strptime(match[1], "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=dt.UTC)
        except ValueError:
            pass
    return None


def _valid_project(row: object) -> bool:
    if (
        not isinstance(row, dict)
        or not isinstance(row.get("pathname"), str)
        or not row["pathname"].strip()
    ):
        return False
    aliases = row.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
        return False
    for key in ("identity_observation", "status_observation", "observations"):
        if not isinstance(row.get(key, {}), dict):
            return False
    return all(
        isinstance(meta, dict) and isinstance(meta.get("conversion", {}), dict)
        for meta in row.get("observations", {}).values()
    )


def read_snapshot(path: Path) -> dict | None:
    """Accept legacy records, but never use a partial catalog after a bad write."""
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    if not isinstance(snapshot, dict) or snapshot.get("publication_status") == "rejected":
        return None
    if "generated_at" in snapshot and parse_time(snapshot["generated_at"]) is None:
        return None
    projects = snapshot.get("projects")
    if not isinstance(projects, list) or not all(map(_valid_project, projects)):
        return None
    return snapshot


def iter_snapshots(
    directory: Path, *, earliest: dt.datetime, before: dt.datetime
) -> Iterator[tuple[dt.datetime, dict]]:
    """Read a half-open window. Standard archive names encode their UTC generation time."""
    for path in sorted(directory.glob("*.json")):
        file_time = _filename_time(path)
        if file_time and not earliest <= file_time < before:
            continue
        snapshot = read_snapshot(path)
        if snapshot is None:
            continue
        generated = parse_time(snapshot.get("generated_at")) or file_time
        if generated and earliest <= generated < before:
            yield generated, snapshot


def recent_catalogs(directory: Path, *, now: dt.datetime | None = None) -> Iterator[dict]:
    """Newest usable catalog first, including successful same-second retries."""
    now = now or dt.datetime.now(dt.UTC)
    for path in sorted(directory.glob("*.json"), reverse=True):
        snapshot = read_snapshot(path)
        if not snapshot or not snapshot["projects"]:
            continue
        generated = parse_time(snapshot.get("generated_at"))
        if (
            generated
            and generated <= now
            and all(
                isinstance(row.get("status"), str) and row["status"] for row in snapshot["projects"]
            )
        ):
            yield snapshot


def save_attempt(directory: Path, snapshot: dict, *, rejected: bool) -> Path:
    """Keep rejected attempts for diagnosis without promoting them on the next run."""
    stamp = snapshot["generated_at"].replace(":", "-")
    path = directory / f"{stamp}.json"
    attempt = 1
    while path.exists():
        path = directory / f"{stamp}_attempt{attempt:03d}.json"
        attempt += 1
    if rejected:
        snapshot = {**snapshot, "publication_status": "rejected"}
    write_json_atomic(path, snapshot)
    return path
