"""Build an additive, offline follower supplement from one archived edition.

    python -m scripts.recover_followers data/history/2026-12-13T13-15-19Z.json

Use --output for a separate copy. No edits to archived data or earlier editions.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
from pathlib import Path
from urllib.parse import quote

from scraper.atomic import write_text_atomic
from scraper.follower_intervals import HISTORY_SPAN, annotate_intervals, reading_time
from scraper.history import iter_snapshots, read_snapshot
from scraper.identity import verified_id
from scraper.observations import parse_time

BEIJING = dt.timezone(dt.timedelta(hours=8))
REPORTS = Path(__file__).resolve().parents[1] / "reports"


def _local(value):
    at = parse_time(value)
    return at.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S") if at else ""


def _title(row):
    # Project names are external text, including Markdown syntax and formula prefixes.
    title = " ".join((row.get("title") or row["pathname"]).split())
    return "'" + title if title.startswith(("=", "+", "-", "@")) else title


def _url(row):
    return "https://www.kickstarter.com" + quote(row["pathname"], safe="/%")


def _link(row):
    title = _title(row)
    for mark in r"\[]|<>*_":
        title = title.replace(mark, "\\" + mark)
    return f"[{title}]({_url(row)})"


def _records(rows, now):
    for row in rows:
        if row.get("status") != "prelaunch" or row.get("delta_followers") is not None:
            continue
        info = row.get("delta_meta", {})
        if info.get("delta_followers", {}).get("status") == "valid":
            continue
        interval = info.get("follower_interval") or {}
        fresh = reading_time(row, now)
        obs = row.get("observations", {}).get("followers", {})
        yield (
            {
                "项目": _title(row),
                "项目链接": _url(row),
                "官方 ID": verified_id(row),
                "状态": "区间可比" if interval else ("缺少可比基线" if fresh else "本次无有效读数"),
                "开始时间（北京）": _local(interval.get("from")),
                "开始关注数": interval.get("from_value"),
                "结束时间（北京）": _local(obs.get("observed_at")) if fresh else "",
                "结束关注数": row["followers"] if fresh else None,
                "间隔秒数": interval.get("seconds"),
                "区间净增": interval.get("change"),
                "上次记录时间（北京）": _local(obs.get("observed_at")) if not fresh else "",
                "本次尝试时间（北京）": _local(obs.get("attempted_at")),
                "观测状态": obs.get("status"),
                "数据来源": obs.get("source"),
            },
            row,
        )


def render(rows, now, csv_name, history, source_name):
    day = now.astimezone(BEIJING).date()
    records = sorted(
        _records(rows, now),
        key=lambda pair: (
            pair[0]["区间净增"] is None,
            -(pair[0]["区间净增"] or 0),
            pair[0]["状态"],
            pair[0]["项目"],
        ),
    )
    if not records:
        raise ValueError("No prelaunch projects missing a daily follower delta")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(records[0][0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(item for item, _ in records)

    changes = [item["区间净增"] for item, _ in records if item["区间净增"] is not None]
    n = len(changes)
    missing = len(records) - n
    unobserved = sum(item["状态"] == "本次无有效读数" for item, _ in records)
    out = [f"# {day} 预热项目关注数补充", ""]
    if changes:
        net = sum(changes)
        direction = "净增" if net >= 0 else "净减"
        hours = [item["间隔秒数"] / 3600 for item, _ in records[:n]]
        span = (
            f"{min(hours):.1f}–{max(hours):.1f}"
            if round(min(hours), 1) != round(max(hours), 1)
            else f"{min(hours):.1f}"
        )
        out.extend(
            [
                f"**{n} 个项目在约 {span} 小时内合计{direction} {abs(net):,} 次关注。** "
                f"其中 {sum(v > 0 for v in changes)} 个增加，{changes.count(0)} 个持平，{sum(v < 0 for v in changes)} 个减少。",
                "",
            ]
        )
    previous = day - dt.timedelta(days=1)
    prev = [(at, snap) for at, snap in history if at.astimezone(BEIJING).date() == previous]
    if prev and not any(reading_time(row, at) for at, snap in prev for row in snap["projects"]):
        out.extend([f"{previous} 的存档没有有效的预热关注数。", ""])
    out.extend(
        [
            f"本次有 {len(records)} 个预热项目缺少日增量。其中 {missing} 个项目也无法计算区间变化，{missing - unobserved} 个缺少可比基线，{unobserved} 个本次无有效读数。",
            "",
            "仅比较同一 Kickstarter 官方项目 ID 在预热阶段的两次有效实测。两次观测相距 36 至 60 小时，"
            "均来自 Kickstarter GraphQL。净增按结束值减开始值计算，不折算成日增量。所有时间均为北京时间。",
            "",
            f"[下载项目明细 CSV]({csv_name}) · [本期快照](../data/history/{quote(source_name)}) · [历史快照](../data/history/) · 数据截至 {_local(now.isoformat())}",
            "",
        ]
    )
    if changes:
        out.extend(
            [
                "## 按区间净增排序",
                "",
                "| 排名 | 项目 | 区间净增 | 开始关注数 | 结束关注数 | 开始时间 | 结束时间 |",
                "| ---: | --- | ---: | ---: | ---: | --- | --- |",
            ]
        )
        for rank, (item, row) in enumerate(records[:n], 1):
            change = item["区间净增"]
            out.append(
                f"| {rank} | {_link(row)} | {f'{change:+,}' if change else '0'} | "
                f"{item['开始关注数']:,} | {item['结束关注数']:,} | "
                f"{item['开始时间（北京）']} | {item['结束时间（北京）']} |"
            )
        out.append("")
    if missing:
        out.extend(
            [
                "## 尚无法计算区间变化",
                "",
                "仅列本次有效关注数。未更新项目保留上次记录时间，时间未知时留空。",
                "",
                "| 项目 | 缺口 | 本次有效关注数 | 最近记录时间 |",
                "| --- | --- | ---: | --- |",
            ]
        )
        for item, row in records[n:]:
            when = item["结束时间（北京）"] or item["上次记录时间（北京）"]
            value = item["结束关注数"]
            out.append(
                f"| {_link(row)} | {item['状态']} | {value if value is not None else '—'} | {when} |"
            )
    return "\n".join(out) + "\n", "\ufeff" + buf.getvalue()


def build(path: Path, output: Path):
    snapshot = read_snapshot(path)
    now = parse_time((snapshot or {}).get("generated_at"))
    if not snapshot or not now:
        raise ValueError("Expected an accepted snapshot with a generation timestamp")
    history = list(iter_snapshots(path.parent, earliest=now - HISTORY_SPAN, before=now))
    rows = snapshot["projects"]
    annotate_intervals(rows, history, now=now)
    stem = f"{now.astimezone(BEIJING).date()}-follower-recovery"
    md_file, csv_file = output / f"{stem}.md", output / f"{stem}.csv"
    md, data = render(rows, now, csv_file.name, history, path.name)
    files = [(csv_file, data), (md_file, md)]
    for dest, content in files:
        if dest.exists() and dest.read_text(encoding="utf-8") != content:
            raise FileExistsError(f"Refusing to overwrite {dest}. Choose another --output.")
    for dest, content in files:
        if not dest.exists():
            write_text_atomic(dest, content)
    return md_file, csv_file


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output", type=Path, default=REPORTS)
    args = parser.parse_args()
    print(*build(args.snapshot, args.output), sep="\n")
