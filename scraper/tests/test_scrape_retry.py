"""Replay the recovery workflow offline. Its API and clock are local fixtures."""

import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/scrape-retry.yml"
RUN = {
    "id": 48976894208,
    "event": "schedule",
    "status": "completed",
    "conclusion": "success",
    "created_at": "2026-12-12T12:56:54Z",
    "updated_at": "2026-12-12T13:12:24Z",
}
# Never invoke the installed gh. Fail on unexpected operations.
STUB = """
date() { echo "$NOW"; }
gh() {
  case "$*" in
    "api repos/test/tracker/actions/workflows/scrape.yml/runs?branch=main&per_page=1")
      if [[ -e inspected ]]; then echo "$LATEST"; else echo "$FIRST"; fi ;;
    "api repos/test/tracker/commits?sha=main&path=data/projects.json&per_page=1")
      echo "$COMMITS" ;;
    "run view 48976894208 --repo test/tracker --log")
      touch inspected
      echo "$LOG" ;;
    "workflow run scrape.yml --repo test/tracker --ref main -f refresh_only=true")
      echo dispatch ;;
    *) echo "Unexpected command: $*" >&2; exit 2 ;;
  esac
}
"""


@pytest.mark.skipif(not shutil.which("jq") or not shutil.which("bash"), reason="requires bash + jq")
@pytest.mark.parametrize(
    ("run", "now", "log", "saved", "latest", "expected"),
    [
        ({}, "16:17", "DATA REFRESH DEGRADED", "13:10", {}, 1),
        ({}, "18:17", "BROADCAST BLOCKED", "13:10", {}, 1),
        ({}, "16:17", "Healthy", "13:10", {}, 0),
        ({}, "14:00", "DATA REFRESH DEGRADED", "13:10", {}, 0),
        ({}, "23:47", "DATA REFRESH DEGRADED", "13:10", {}, 0),
        ({"created_at": "2026-12-11T13:00:00Z"}, "16:17", "BROADCAST BLOCKED", "13:10", {}, 0),
        ({"event": "workflow_dispatch"}, "16:17", "BROADCAST BLOCKED", "13:10", {}, 0),
        ({"status": "in_progress"}, "16:17", "BROADCAST BLOCKED", "13:10", {}, 0),
        ({"conclusion": "failure"}, "16:17", "BROADCAST BLOCKED", "13:10", {}, 0),
        ({}, "16:17", "DATA REFRESH DEGRADED", "15:30", {}, 0),
        ({}, "16:17", "DATA REFRESH DEGRADED", "13:10", {"event": "workflow_dispatch"}, 0),
    ],
)
def test_retry(tmp_path, run, now, log, saved, latest, expected):
    job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["recover"]
    script = job["steps"][0]["run"]
    clock = dt.datetime.fromisoformat(f"2026-12-12T{now}:00+00:00")
    result = subprocess.run(
        ["bash", "-e", "-c", STUB + script],
        cwd=tmp_path,
        env={
            "GITHUB_REPOSITORY": "test/tracker",
            "NOW": str(int(clock.timestamp())),
            "LOG": log,
            "FIRST": json.dumps({"workflow_runs": [RUN | run]}),
            "LATEST": json.dumps({"workflow_runs": [RUN | run | latest]}),
            "COMMITS": json.dumps([{"commit": {"committer": {"date": f"2026-12-12T{saved}:00Z"}}}]),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines().count("dispatch") == expected
