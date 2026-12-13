"""Reconcile discovery and catalog refreshes without changing historical evidence."""

from __future__ import annotations

import datetime as dt

from .identity import verified_id
from .money import observe_money
from .observations import METRICS, FetchResults, carry, carry_row, observe, parse_time
from .project import slug_from_pathname

_UNKNOWN_TIME = dt.datetime.min.replace(tzinfo=dt.UTC)


def _time(meta: dict) -> dt.datetime:
    return parse_time(meta.get("observed_at")) or _UNKNOWN_TIME


def _prefer(update: dict, current: dict) -> bool:
    return update.get("status") == "fresh" and (
        current.get("status") != "fresh" or _time(update) > _time(current)
    )


def _merge_discovery(row: dict, update: dict, old: dict, at: str) -> None:
    """Choose each field independently. Ties preserve the discovery value."""
    identities = [item for item in (row, update, old) if verified_id(item)]
    if identities:
        latest = max(identities, key=lambda item: _time(item["identity_observation"]))
        row["project_id"] = latest["project_id"]
        row["identity_observation"] = latest["identity_observation"]
        row["aliases"] = sorted(
            {
                alias
                for item in identities
                if verified_id(item) == verified_id(row)
                for alias in item.get("aliases", [])
            }
        )

    for key in METRICS:
        current = row["observations"].get(key, {})
        candidate = update.get("observations", {}).get(key, {})
        if _prefer(candidate, current):
            row[key] = update[key]
            row["observations"][key] = candidate
            if key == "pledged_native":
                row["native_currency"] = candidate["unit"]
        elif current.get("status") != "fresh":
            carry(row, old, key, at=at, reason=current.get("reason") or "source_missing")

    state = row.get("status_observation", {})
    observed = update.get("status_observation", {})
    if _prefer(observed, state) or (state.get("status") != "fresh" and update.get("status")):
        for key in ("status", "raw_state", "status_observation"):
            row[key] = update.get(key)
    if row.get("deadline") is None:
        row["deadline"] = update.get("deadline") or old.get("deadline")
    if not row.get("blurb_zh"):
        row["blurb_zh"] = old.get("blurb_zh")


def _apply_extra(row: dict, key: str, result: FetchResults, *, at: str) -> None:
    """The same supplemental evidence rules apply to both new and known projects."""
    slug = slug_from_pathname(row["pathname"])
    if slug not in result:
        return
    value = result[slug]
    if value is None:
        if row["observations"][key]["status"] != "fresh":
            carry(row, row, key, at=at, reason=result.errors.get(slug) or "fetch_failed")
        return
    observed_at = result.observed_at.get(slug) or at
    money = result.money.get(slug)
    if money:
        observe_money(row, key, money, at=observed_at, source="ks_graphql")
    else:
        observe(row, key, value, at=observed_at, source="ks_graphql")


def merge_catalog(
    discovered: list[dict],
    refreshed: list[dict],
    previous: list[dict],
    watches: FetchResults,
    minimums: FetchResults,
    *,
    at: str,
) -> list[dict]:
    """Mutate this run's rows only. Keep known projects missed by discovery."""
    prior = {row["pathname"]: row for row in previous}
    updates = {row["pathname"]: row for row in refreshed}
    rows = list(discovered)
    for row in discovered:
        path = row["pathname"]
        _merge_discovery(row, updates.pop(path, {}), prior.pop(path, {}), at)
    for path, old in prior.items():
        rows.append(updates.get(path) or carry_row(old, at=at))
    for row in rows:
        _apply_extra(row, "followers", watches, at=at)
        _apply_extra(row, "min_pledge_usd", minimums, at=at)
    return rows
