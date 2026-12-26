"""Offline collection failures must not replace or contaminate earlier evidence."""

from __future__ import annotations

import copy
import datetime as dt
import json

import pytest

from scraper import anomalies, history, momentum, refresh, report, run, weekly
from scraper.catalog import merge_catalog
from scraper.discover import _hit_from_proj
from scraper.money import to_usd
from scraper.observations import FetchResults, observe

NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)
PATH = "/projects/example/clock"


def stamp(days=0):
    return (NOW - dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")


def snapshot(days=1):
    row = {"pathname": PATH, "status": "prelaunch", "blurb_zh": "时钟"}
    observe(row, "followers", 80, at=stamp(days), source="ks_graphql")
    return {"generated_at": stamp(days), "projects": [row]}


@pytest.mark.parametrize(
    "bad",
    [
        "unknown",
        [],
        None,
        {},
        {"projects": []},
        {"projects": [None]},
        {"projects": [{}]},
        {"projects": [{"pathname": [], "status": "live"}]},
        {"projects": [{"pathname": PATH, "observations": {"followers": None}}]},
        {"projects": [{"pathname": PATH, "aliases": "invalid"}]},
        {"projects": [{"pathname": PATH, "identity_observation": False}]},
        {"projects": [{"pathname": PATH}], "generated_at": "corrupt"},
        snapshot(-1),
    ],
)
def test_unusable_latest_record_does_not_destroy_catalog(tmp_path, bad):
    previous = snapshot()
    history.save_attempt(tmp_path, previous, rejected=False)
    (tmp_path / "latest.json").write_text(json.dumps(bad))
    assert next(history.recent_catalogs(tmp_path)) == previous


def test_history_selection_is_consistent_across_outputs(tmp_path, monkeypatch):
    for module in (report, weekly, anomalies, momentum):
        monkeypatch.setattr(module, "HISTORY", tmp_path)
    monkeypatch.setattr(refresh, "HISTORY_DIR", tmp_path)
    good = snapshot(7)
    current = snapshot(1)
    history.save_attempt(tmp_path, good, rejected=False)
    history.save_attempt(tmp_path, current, rejected=False)
    for days in [7, 1, 0]:
        rejected = {**snapshot(days), "debug": True}
        path = history.save_attempt(tmp_path, rejected, rejected=True)
        assert json.loads(path.read_text())["publication_status"] == "rejected"
        assert "publication_status" not in rejected
    assert refresh.latest_history_snapshot() == current
    assert report.find_prev_snapshot() == good
    assert anomalies._load_history_snapshot(7) == good
    assert [s for _, s in weekly._load_snapshots_for_week()] == [good, current]
    assert momentum.find_prev_snapshot()[0] == current
    assert momentum.find_week_ago_snapshot()[0] == good


@pytest.fixture
def isolated_run(tmp_path, monkeypatch):
    directory = tmp_path / "history"
    monkeypatch.setattr(refresh, "HISTORY_DIR", directory)
    monkeypatch.setattr(momentum, "HISTORY", directory)
    monkeypatch.setattr(run, "HISTORY", directory)
    monkeypatch.setattr(run, "DATA", tmp_path)
    monkeypatch.setattr(run, "crawl_discover", lambda: {})
    monkeypatch.setattr(run, "load_blurbs_zh", lambda: {})
    monkeypatch.setattr(run, "open_transport", lambda **kwargs: None)
    monkeypatch.setattr(run, "translate_fill_missing", lambda rows: None)
    return directory


def test_below_floor_rerun_never_replaces_original_or_seeds_next_run(
    tmp_path, monkeypatch, isolated_run
):
    prior = snapshot()
    directory = isolated_run
    history.save_attempt(directory, prior, rejected=False)
    (tmp_path / "projects.json").write_text(json.dumps(prior))
    monkeypatch.setattr(run, "MIN_KEPT_FLOOR", 2)
    monkeypatch.setattr(run, "_publish", lambda *args: pytest.fail("published invalid snapshot"))
    assert run.run() == 2
    assert refresh.latest_history_snapshot() == prior
    assert json.loads((tmp_path / "projects.json").read_text()) == prior
    assert len(list(directory.glob("*.json"))) == 2
    assert not (tmp_path / "live.json").exists()


def test_refresh_and_exports_share_a_single_read_only_baseline(tmp_path, monkeypatch, isolated_run):
    prior = snapshot()
    original = copy.deepcopy(prior)
    reads = []

    def read_once():
        reads.append(1)
        assert len(reads) == 1
        return prior

    monkeypatch.setattr(refresh, "latest_history_snapshot", read_once)
    monkeypatch.setattr(run, "MIN_KEPT_FLOOR", 1)
    exports = []
    monkeypatch.setattr(run, "_publish", lambda out, before, unknown: exports.append(before))
    assert run.run() == 0
    assert reads == [1] and exports == [original]
    assert prior == original
    result = json.loads((tmp_path / "projects.json").read_text())
    assert result["projects"][0]["observations"]["followers"]["observed_at"] == stamp(1)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-12-20T08:00:00+08:00", 1797724800),
        (1797724800, 1797724800),
        ("1797724800", 1797724800),
        (None, 1234),
        ("invalid", 1234),
        (True, 1234),
        (1797724800000, 1234),
    ],
)
def test_transition_to_live_preserves_or_updates_deadline(raw, expected):
    old = {**snapshot()["projects"][0], "deadline": 1234}
    rows, _ = refresh.apply_refresh([old], {"clock": {"deadlineAt": raw, "state": "LIVE"}})
    assert rows[0]["status"] == "live"
    assert rows[0]["deadline"] == expected
    assert old["deadline"] == 1234


def test_one_merge_preserves_evidence_for_failed_and_successful_fields():
    previous = snapshot()["projects"]
    original = copy.deepcopy(previous)
    data = {"clock": {"state": "SUBMITTED", "observed_at": stamp(1), "deadlineAt": 1797724800}}
    updated, _ = refresh.apply_refresh(previous, data)
    hit = _hit_from_proj(
        {
            "state": "live",
            "backers_count": 0,
            "currency": "USD",
            "urls": {"web": {"project": "https://www.kickstarter.com" + PATH}},
        }
    )
    row = run.build_row(
        hit,
        followers=None,
        confidence="高",
        reason="fixture",
        matched_brand=None,
        matched_brand_zh=None,
        blurb_zh=None,
    )
    watchers, minimums = FetchResults(["clock"]), FetchResults(["clock"])
    watchers.errors["clock"] = "http_500"
    minimums["clock"] = 10
    minimums.money["clock"] = to_usd(80, "HKD", "HKD", 0.125)
    minimums.observed_at["clock"] = stamp()
    (merged,) = merge_catalog([row], updated, previous, watchers, minimums, at=stamp())
    assert merged["status"] == "live" and merged["backers"] == 0
    assert merged["deadline"] == 1797724800 and merged["blurb_zh"] == "时钟"
    assert merged["followers"] == 80
    evidence = merged["observations"]["followers"]
    assert evidence["observed_at"] == stamp(1)
    assert evidence["status"] == "stale" and evidence["reason"] == "http_500"
    assert merged["min_pledge_usd"] == 10
    assert merged["observations"]["min_pledge_usd"]["conversion"]["currency"] == "HKD"
    assert previous == original


@pytest.mark.parametrize(
    ("count", "fresh", "expected"), [(None, False, 0), (0, False, 0), (0, True, 1)]
)
def test_only_a_measured_zero_is_a_follower_crash(monkeypatch, count, fresh, expected):
    monkeypatch.setattr(anomalies, "_load_history_snapshot", lambda days: None)
    prior = snapshot()
    current = snapshot(0)
    row = current["projects"][0]
    row["followers"] = count
    if not fresh:
        row["observations"]["followers"]["status"] = "stale"
    assert len(anomalies.detect(current, prior)["reverted"]) == expected
