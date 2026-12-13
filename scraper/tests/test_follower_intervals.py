"""A missing day stays missing even when an older observation is usable."""

from __future__ import annotations

import copy
import csv
import datetime as dt
import json

import pytest

from scraper import momentum, report
from scraper.api import build_payload
from scraper.follower_intervals import annotate_intervals
from scraper.identity import observe_identity
from scraper.observations import observe
from scraper.quality import assess
from scripts.recover_followers import build

NOW = dt.datetime(2026, 12, 13, 13, 15, tzinfo=dt.UTC)


def _row(hours=0, count=8, pid=1):
    when = (NOW - dt.timedelta(hours=hours)).isoformat()
    path = f"/projects/test/{pid}"
    p = {
        "title": f"Test {pid}",
        "pathname": path,
        "url": "https://www.kickstarter.com" + path,
        "status": "prelaunch",
        "raw_state": "submitted",
        "status_observation": {"status": "fresh", "source": "ks_discover", "observed_at": when},
        "delta_followers": None,
        "delta_meta": {"delta_followers": {"status": "unavailable"}},
    }
    observe_identity(p, pid, p["url"], at=when, source="ks_discover")
    observe(p, "followers", count, at=when, source="ks_graphql")
    return p


def _save(directory, hours, projects, **kwargs):
    when = NOW - dt.timedelta(hours=hours)
    path = directory / when.strftime("%Y-%m-%dT%H-%M-%SZ.json")
    path.write_text(json.dumps({"generated_at": when.isoformat(), "projects": projects, **kwargs}))
    return path


def _interval(row):
    return row["delta_meta"].get("follower_interval")


@pytest.mark.parametrize(("hours", "change"), [(36, 7), (48, 0), (60, -4)])
def test_intervals_are_independent_of_daily_and_weekly_metrics(
    tmp_path, monkeypatch, hours, change
):
    monkeypatch.setattr(momentum, "HISTORY", tmp_path)
    baseline = _row(hours, 8 - change)
    baseline["pathname"] = "/projects/test/old-name"
    _save(tmp_path, hours, [baseline])
    _save(tmp_path, 40, [_row(40, 500)], publication_status="rejected")
    _save(tmp_path, 168, [_row(168, 4)])
    row = _row()
    snapshot = {"generated_at": NOW.isoformat(), "projects": [row]}
    quality = assess(snapshot, now=NOW)
    daily, weekly = momentum.compute_all_deltas([row], now=NOW)
    assert row["delta_followers"] is None and daily["top_followers"] == []
    assert row["delta_meta"]["delta_followers"]["status"] == "unavailable"
    assert row["weekly_delta_followers"] == 4 and weekly["top_weekly_followers"] == [
        (row["pathname"], 4)
    ]
    assert _interval(row)["change"] == change
    assert _interval(row)["seconds"] == hours * 3600
    assert _interval(row)["from_value"] == 8 - change
    assert _interval(row)["to_value"] == 8
    assert assess(snapshot, now=NOW)["metrics"] == quality["metrics"]
    assert _interval(build_payload(snapshot)["projects"][0]) == _interval(row)
    section = report.make_report(snapshot, None)
    assert "预热关注补充" in section and f"{hours:.1f} 小时" in section
    assert f"| {change:+,} |" in section
    _save(tmp_path, 24, [_row(24, 8)])
    momentum.compute_deltas([row], now=NOW)
    assert row["delta_followers"] == 0
    assert _interval(row) is None
    assert "预热关注补充" not in report.make_report(snapshot, None)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("status", "live"),
        ("project_id", 77),
        ("identity_observation.source", "external"),
        ("identity_observation.observed_at", None),
        ("status_observation.status", "stale"),
        ("status_observation.raw_state", "LIVE"),
        ("observations.followers.status", "stale"),
        ("observations.followers.source", "fixture"),
        ("observations.followers.unit", "USD"),
        ("observations.followers.basis", "backers"),
        ("observations.followers.attempt_status", "failed"),
        ("observations.followers.observed_at", None),
        ("followers", True),
        ("followers", -1),
        ("followers", 3.1),
    ],
)
@pytest.mark.parametrize("bad_end", [False, True])
def test_invalid_endpoints_do_not_qualify(field, bad, bad_end):
    old, current = _row(48), _row()
    item = current if bad_end else old
    *parents, key = field.split(".")
    for parent in parents:
        item = item[parent]
    item[key] = bad
    annotate_intervals([current], [(NOW - dt.timedelta(hours=48), {"projects": [old]})], now=NOW)
    assert _interval(current) is None


@pytest.mark.parametrize("hours", [24, 35.99, 60.01, 96])
def test_times_come_from_observations_not_snapshot_date(hours):
    row = _row()
    annotate_intervals(
        [row], [(NOW - dt.timedelta(hours=36), {"projects": [_row(hours)]})], now=NOW
    )
    assert _interval(row) is None


def test_duplicate_or_contradictory_identity_cannot_bypass_latest_observation():
    row = _row()
    prior = (NOW - dt.timedelta(hours=48), {"projects": [_row(48)]})
    for newer in (
        [_row(24)],
        [_row(40), _row(40)],
        [dict(_row(40), status="live")],
        [_row(48, 12)],
    ):
        annotate_intervals(
            [row], [prior, (NOW - dt.timedelta(hours=24), {"projects": newer})], now=NOW
        )
        assert _interval(row) is None
    annotate_intervals([row, copy.deepcopy(row)], [prior], now=NOW)
    assert _interval(row) is None


def test_offline_supplement_is_complete_sorted_reproducible_and_additive(tmp_path):
    source, out = tmp_path / "history", tmp_path / "reports"
    source.mkdir()
    _save(source, 48, [_row(48, x, x) for x in range(1, 4)])
    _save(source, 24, [])
    stale = _row(48, 5, 5)
    stale["observations"]["followers"]["status"] = "stale"
    stale["title"] = "=untrusted | test"
    path = _save(source, 0, [_row(0, 0, 3), stale, _row(0, 1, 1), _row(0, 8, 2), _row(0, 0, 4)])
    before = {f: f.read_bytes() for f in source.iterdir()}
    md, table = build(path, out)
    assert (md, table) == build(path, out)
    assert {f: f.read_bytes() for f in source.iterdir()} == before
    with table.open(encoding="utf-8-sig", newline="") as stream:
        data = list(csv.DictReader(stream))
    assert [r["区间净增"] for r in data] == ["6", "0", "-3", "", ""]
    gaps = {r["官方 ID"]: r for r in data if not r["区间净增"]}
    assert gaps["4"]["结束关注数"] == "0" and gaps["4"]["状态"] == "缺少可比基线"
    assert gaps["5"]["结束关注数"] == "" and gaps["5"]["状态"] == "本次无有效读数"
    assert gaps["5"]["项目"].startswith("'=")
    assert "2026-12-12 的存档没有有效的预热关注数" in md.read_text()
    assert "2026-12-11 21:15:00" in md.read_text()
    assert md.read_text().count("https://www.kickstarter.com/projects/test/") == 5
    md.write_text("existing")
    with pytest.raises(FileExistsError):
        build(path, out)
    assert md.read_text() == "existing"
