"""Supplement a missing daily change with two actual prelaunch readings.

Keep this evidence separate from daily and weekly deltas. A carried count, a
snapshot's generation time or an estimate cannot stand in for an observation.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter

from .identity import verified_id
from .observations import is_fresh, parse_time

MIN_INTERVAL = dt.timedelta(hours=36)
MAX_INTERVAL = dt.timedelta(hours=60)
MAX_AGE = dt.timedelta(hours=30)
HISTORY_SPAN = MAX_INTERVAL + MAX_AGE


def reading_time(row, as_of):
    """Return the reading time only for an independently verified endpoint."""
    state = row.get("status_observation", {})
    metric = row.get("observations", {}).get("followers", {})
    count = row.get("followers")
    if not (
        row.get("status") == "prelaunch"
        and verified_id(row)
        and state.get("status") == "fresh"
        and state.get("source") in ("ks_graphql", "ks_discover")
        and str(state.get("raw_state") or row.get("raw_state") or "").upper()
        in ("STARTED", "SUBMITTED")
        and type(count) is int
        and count >= 0
        and metric.get("source") == "ks_graphql"
        and metric.get("attempt_status") == "success"
        and metric.get("unit") == "count"
        and metric.get("basis") == "followers"
        and is_fresh(row, "followers", as_of)
    ):
        return None
    for evidence in (row["identity_observation"], state):
        at = parse_time(evidence.get("observed_at"))
        if not at or not dt.timedelta() <= as_of - at <= MAX_AGE:
            return None
    return parse_time(metric["observed_at"])


def annotate_intervals(rows, history, *, now):
    """Attach an interval only when the most recent prior reading qualifies."""
    current = {}
    ids = Counter(verified_id(row) for row in rows)
    for row in rows:
        meta = row.get("delta_meta", {})
        meta.pop("follower_interval", None)
        if (
            row.get("delta_followers") is not None
            or meta.get("delta_followers", {}).get("status") == "valid"
        ):
            continue
        at = reading_time(row, now)
        if at and ids[row["project_id"]] == 1:
            current[row["project_id"]] = (at, row)
    if not current:
        return

    latest = {}
    blocked = set()
    for stamp, snapshot in history:
        if (
            not now - HISTORY_SPAN <= stamp < now
            or snapshot.get("publication_status") == "rejected"
        ):
            continue
        seen = set()
        for row in snapshot["projects"]:
            pid = row.get("project_id")
            if type(pid) is not int or pid not in current or not verified_id(row):
                continue
            if pid in seen:
                blocked.add(pid)
            seen.add(pid)
            if row.get("status") != "prelaunch":
                blocked.add(pid)
                continue
            at = reading_time(row, stamp)
            if at is None or at >= current[pid][0]:
                continue
            if pid not in latest or at > latest[pid][0]:
                latest[pid] = (at, row)
            elif at == latest[pid][0] and row["followers"] != latest[pid][1]["followers"]:
                blocked.add(pid)

    for pid, (start, old) in latest.items():
        end, row = current[pid]
        if pid in blocked or not MIN_INTERVAL <= end - start <= MAX_INTERVAL:
            continue
        row.setdefault("delta_meta", {})["follower_interval"] = {
            "from": old["observations"]["followers"]["observed_at"],
            "to": row["observations"]["followers"]["observed_at"],
            "seconds": (end - start).total_seconds(),
            "from_value": old["followers"],
            "to_value": row["followers"],
            "change": row["followers"] - old["followers"],
            "source": "ks_graphql",
            "basis": "followers",
            "unit": "count",
        }
