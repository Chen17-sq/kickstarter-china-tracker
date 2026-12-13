"""Tests for momentum.py — Δ computation + top movers + projection."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from scraper.momentum import (
    compute_all_deltas,
    compute_deltas,
    compute_weekly_deltas,
    conversion_per_backer,
    conversion_per_watcher,
    find_week_ago_snapshot,
    projected_total,
    top_movers_from_rows,
)
from scraper.observations import observe

NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)


def verified(rows, days=0):
    at = (NOW - dt.timedelta(days=days)).isoformat()
    for row in rows:
        for key in ("followers", "backers", "pledged_usd"):
            observe(row, key, row.get(key), at=at, source="fixture")
    return rows


# ── conversion_per_watcher ────────────────────────────────────────

def test_cpw_basic():
    p = {"followers": 1000, "pledged_usd": 50_000}
    assert conversion_per_watcher(verified([p])[0]) == 50.0


def test_cpw_zero_followers_returns_none():
    """Avoid division by zero — should return None, not crash."""
    assert conversion_per_watcher({"followers": 0, "pledged_usd": 5000}) is None
    assert conversion_per_watcher({"followers": None, "pledged_usd": 5000}) is None


def test_cpw_bad_types_returns_none():
    assert conversion_per_watcher({"followers": "n/a", "pledged_usd": 5000}) is None


# ── conversion_per_backer ─────────────────────────────────────────

def test_cpb_basic():
    p = {"backers": 100, "pledged_usd": 50_000}
    assert conversion_per_backer(verified([p])[0]) == 500.0


def test_cpb_zero_backers_returns_none():
    assert conversion_per_backer({"backers": 0, "pledged_usd": 100}) is None


# ── top_movers_from_rows ──────────────────────────────────────────

def test_top_movers_picks_positives():
    rows = [
        {"pathname": "/a", "delta_followers": 50},
        {"pathname": "/b", "delta_followers": -10},  # negative → excluded
        {"pathname": "/c", "delta_followers": 200},
        {"pathname": "/d", "delta_followers": 0},   # zero → excluded
        {"pathname": "/e", "delta_followers": 100},
    ]
    movers = top_movers_from_rows(rows, "delta_followers", n=3)
    assert [m["pathname"] for m in movers] == ["/c", "/e", "/a"]


def test_top_movers_handles_missing_key():
    """Rows without the requested key should be silently skipped."""
    rows = [
        {"pathname": "/a", "delta_followers": 100},
        {"pathname": "/b"},  # no delta_followers
    ]
    movers = top_movers_from_rows(rows, "delta_followers", n=3)
    assert len(movers) == 1
    assert movers[0]["pathname"] == "/a"


# ── projected_total ───────────────────────────────────────────────

def test_projected_total_non_live_returns_none():
    """Only live projects get a projection."""
    p = {
        "status": "prelaunch",
        "launched_at": 100, "deadline": 200, "pledged_usd": 5000,
    }
    assert projected_total(p) is None


def test_projected_total_extrapolates_linearly():
    """5 days in, raised $5k, 30-day campaign → projected $30k.

    Day1 spike effects mean the real total is usually lower, but the
    function explicitly says "treat as upper bound" so we test the math
    not the realism."""
    now = dt.datetime.now(dt.UTC).timestamp()
    launched = now - 5 * 86400
    deadline = launched + 30 * 86400
    p = {
        "status": "live",
        "launched_at": launched,
        "deadline": deadline,
        "pledged_usd": 5000.0,
    }
    proj = projected_total(verified([p])[0])
    assert proj is not None
    # 5 days in → $1000/day → 30 days × $1000 = $30K
    assert 29_000 < proj < 31_000, f"got {proj}"


def test_projected_total_too_early_returns_none():
    """Less than 0.5 day in → too early to project linearly."""
    now = dt.datetime.now(dt.UTC).timestamp()
    p = {
        "status": "live",
        "launched_at": now - 3600,  # 1 hour in
        "deadline": now + 30 * 86400,
        "pledged_usd": 100.0,
    }
    assert projected_total(p) is None


def test_projected_total_invalid_dates_returns_none():
    """Defensive: bad date inputs shouldn't crash."""
    p = {"status": "live", "launched_at": 0, "deadline": 0, "pledged_usd": 100}
    assert projected_total(p) is None


# ── history-backed deltas ─────────────────────────────────────────

@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setattr("scraper.momentum.HISTORY", tmp_path)
    return tmp_path


def write_snapshot(history, days, rows, *, suffix="", **metadata):
    at = NOW - dt.timedelta(days=days)
    path = history / f"{at:%Y-%m-%dT%H-%M-%SZ}{suffix}.json"
    snapshot = {"generated_at": at.isoformat(), "projects": rows, **metadata}
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return path


def test_compute_deltas_no_prev_returns_empty(history):
    rows = [{"pathname": "/a", "followers": 100}]
    summary = compute_deltas(rows, now=NOW)
    assert summary["prev_at"] is None
    assert summary["top_followers"] == []
    assert rows[0].get("delta_followers") is None


def test_compute_deltas_basic(history):
    """Two projects, one with +50 followers, one with +10 backers."""
    previous = [
        {"pathname": "/a", "followers": 100, "backers": 0, "pledged_usd": 0},
        {"pathname": "/b", "followers": 200, "backers": 5, "pledged_usd": 100.0},
    ]
    write_snapshot(history, 1, verified(previous, days=1))
    rows = verified([
        {"pathname": "/a", "followers": 150, "backers": 0, "pledged_usd": 0},
        {"pathname": "/b", "followers": 200, "backers": 15, "pledged_usd": 250.0},
    ])
    summary = compute_deltas(rows, now=NOW)
    assert rows[0]["delta_followers"] == 50
    assert rows[1]["delta_backers"] == 10
    assert rows[1]["delta_pledged_usd"] == pytest.approx(150.0)
    assert summary["top_followers"][0] == ("/a", 50)
    assert summary["top_backers"][0] == ("/b", 10)


@pytest.mark.parametrize("days", [1, 7])
def test_new_project_no_delta(history, days):
    write_snapshot(history, days, [])
    rows = [{"pathname": "/new", "followers": 50}]
    daily, weekly = compute_all_deltas(rows, now=NOW)
    assert rows[0]["delta_followers"] is None
    assert rows[0]["weekly_delta_followers"] is None
    assert daily["top_followers"] == weekly["top_weekly_followers"] == []


def test_compute_deltas_handles_bad_types(history):
    write_snapshot(history, 1, [{"pathname": "/a", "followers": "n/a", "pledged_usd": "—"}])
    rows = [{"pathname": "/a", "followers": "weird", "pledged_usd": None}]
    summary = compute_deltas(rows, now=NOW)
    assert summary["prev_at"] == (NOW - dt.timedelta(days=1)).isoformat()
    assert rows[0]["delta_followers"] is None


def test_weekly_no_ref_snapshot_returns_empty(history):
    rows = [{"pathname": "/a", "followers": 100, "pledged_usd": 1000.0}]
    summary = compute_weekly_deltas(rows, now=NOW)
    assert summary["ref_at"] is None
    assert summary["age_days"] is None
    assert rows[0].get("weekly_delta_followers") is None


def test_weekly_computes_followers_pledged_backers_delta(history):
    previous = [
        {"pathname": "/a", "followers": 100, "backers": 50, "pledged_usd": 1000.0},
        {"pathname": "/b", "followers": 80, "backers": 20},
    ]
    write_snapshot(history, 7, verified(previous, days=7))
    rows = verified([
        {"pathname": "/a", "followers": 300, "backers": 75, "pledged_usd": 1500.0},
        {"pathname": "/b", "followers": 60, "backers": 20},
    ])
    summary = compute_weekly_deltas(rows, now=NOW)
    assert rows[0]["weekly_delta_followers"] == 200
    assert rows[0]["weekly_delta_backers"] == 25
    assert rows[0]["weekly_delta_pledged_usd"] == pytest.approx(500.0)
    assert rows[1]["weekly_delta_followers"] == -20
    assert rows[1]["weekly_delta_backers"] == 0
    assert summary["age_days"] == 7
    assert summary["top_weekly_followers"] == [("/a", 200)]
    assert summary["top_weekly_backers"] == [("/a", 25)]
    assert summary["top_weekly_pledged"] == [("/a", pytest.approx(500.0))]


def test_joint_deltas_read_each_relevant_snapshot_once(history, monkeypatch):
    for days in range(8, 40):
        write_snapshot(history, days, [])
    write_snapshot(history, 20, [], suffix="_attempt002")
    recent = [
        write_snapshot(history, days, verified([{"pathname": "/old", "followers": 90 - days}], days))
        for days in (1, 7)
    ]
    rows = verified([{"pathname": "/new", "aliases": ["/old"], "followers": 100}])
    separate = verified([{"pathname": "/new", "aliases": ["/old"], "followers": 100}])
    daily = compute_deltas(separate, now=NOW)
    weekly = compute_weekly_deltas(separate, now=NOW)

    reads = []
    original = Path.read_text

    def record_read(path, *args, **kwargs):
        if path.parent == history:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", record_read)
    assert compute_all_deltas(rows, now=NOW) == (daily, weekly)
    assert sorted(reads) == sorted(recent)
    assert rows == separate
    assert rows[0]["delta_followers"] == 11
    assert rows[0]["weekly_delta_followers"] == 17


def test_rejected_or_corrupt_attempt_never_becomes_a_baseline(history):
    bad = verified([{"pathname": "/a", "followers": 999}], days=1)
    write_snapshot(history, 1, bad, publication_status="rejected")
    for index, broken in enumerate(["{", "[]", '{"projects":[null]}', '{"projects":{}}']):
        path = write_snapshot(history, 1, [], suffix=f"_attempt{index:03d}")
        path.write_text(broken, encoding="utf-8")

    rows = verified([{"pathname": "/a", "followers": 110}])
    daily, _ = compute_all_deltas(rows, now=NOW)
    assert daily["prev_at"] is None
    assert daily["delta_seconds"] is None
    assert rows[0]["delta_followers"] is None

    # Legacy attempt with only a filename timestamp and metric evidence.
    good = verified([{"pathname": "/a", "followers": 100}], days=1)
    retry = write_snapshot(history, 1, good, suffix="_attempt004")
    retry.write_text(json.dumps({"projects": good}), encoding="utf-8")
    daily, _ = compute_all_deltas(rows, now=NOW)
    assert daily["delta_seconds"] == 86400
    assert rows[0]["delta_followers"] == 10


def test_retries_supply_independent_fields_without_borrowing_snapshot_time(history):
    previous = verified([{"pathname": "/a", "followers": 80}], days=1)
    write_snapshot(history, 1, previous)
    # The later snapshot retains the original timestamp for the backer count.
    recovered = verified([{"pathname": "/a", "backers": 50}], days=1)
    write_snapshot(history, 0.25, recovered)
    rows = verified([{"pathname": "/a", "followers": 100, "backers": 55}])
    compute_all_deltas(rows, now=NOW)
    assert rows[0]["delta_followers"] == 20
    assert rows[0]["delta_backers"] == 5
    assert rows[0]["delta_meta"]["delta_backers"]["seconds"] == 86400


def test_find_week_ago_returns_none_for_recent_only(monkeypatch, tmp_path):
    """If all history files are <5 days old, return None — no useful weekly compare."""
    fake_hist = tmp_path / "history"
    fake_hist.mkdir()
    # Create 3 files all dated yesterday
    now = dt.datetime.now(dt.UTC)
    for h in [1, 2, 3]:
        ts = (now - dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H-%M-%SZ")
        (fake_hist / f"{ts}.json").write_text('{"projects":[]}', encoding="utf-8")
    monkeypatch.setattr("scraper.momentum.HISTORY", fake_hist)
    ref, ts = find_week_ago_snapshot()
    assert ref is None
    assert ts is None


def test_find_week_ago_picks_closest_to_7_days(monkeypatch, tmp_path):
    """When history spans both 5 and 9 days back, prefer the one closest to 7."""
    fake_hist = tmp_path / "history"
    fake_hist.mkdir()
    now = dt.datetime.now(dt.UTC)
    # Snapshot at -5 days, -7 days, -10 days
    paths_meta = []
    for days in [5, 7, 10]:
        ts_dt = (now - dt.timedelta(days=days))
        ts_str = ts_dt.strftime("%Y-%m-%dT%H-%M-%SZ")
        p = fake_hist / f"{ts_str}.json"
        p.write_text(f'{{"projects":[],"label":"-{days}d"}}', encoding="utf-8")
        paths_meta.append((days, p, ts_dt))
    monkeypatch.setattr("scraper.momentum.HISTORY", fake_hist)
    ref, _ts = find_week_ago_snapshot()
    assert ref is not None
    assert ref["label"] == "-7d"
