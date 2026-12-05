"""Build annotations and aggregate the 20-task results."""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Iterable

from .config import PRODUCTS
from .rules import (
    VERDICTS,
    copy_length_issue,
    first_round_status,
    group_pass,
    issues_from_judge,
    note_from_issues,
    verdict_from_issues,
)


def build_annotation(
    task: dict,
    result: dict,
    copy_judge: dict | None,
    poster_judge: dict | None,
    consistency: dict | None,
    *,
    judge_error: str = "",
) -> tuple[dict, dict]:
    copy_text = result.get("copy_text") or ""
    poster = result.get("poster") or {}
    final_status = first_round_status(copy_text, poster)
    reported_status = result.get("first_round_status") or final_status

    copy_scored = bool(copy_text.strip()) and not result.get("copy_mock") and bool(copy_judge) and not copy_judge.get("error")
    copy_issues = []
    if copy_scored:
        copy_issues.extend(issues_from_judge(copy_judge, asset="copy"))
        copy_issues.extend(copy_length_issue(task, copy_text))
    copy_verdict = verdict_from_issues(copy_issues, copy_scored) if copy_scored else (
        "未生成" if not copy_text.strip() or result.get("copy_mock") else None
    )

    poster_scored = bool(poster.get("path")) and not poster.get("mock") and not poster.get("error") \
        and bool(poster_judge) and not poster_judge.get("error")
    poster_issues = []
    if poster_scored:
        poster_issues.extend(issues_from_judge(poster_judge, asset="poster"))
    poster_verdict = verdict_from_issues(poster_issues, poster_scored) if poster_scored else (
        "未生成" if not poster.get("path") or poster.get("mock") or poster.get("error") else None
    )

    if consistency is None:
        consistent = None
    else:
        consistent = bool(consistency.get("consistent"))
    passed = group_pass(final_status, copy_verdict, poster_verdict, bool(consistent))

    notes = []
    if result.get("copy_mock"):
        notes.append("COPY_MOCK")
    if result.get("copy_error"):
        notes.append("COPY_ERROR:" + str(result["copy_error"])[:100])
    if result.get("poster_error"):
        notes.append("POSTER_ERROR:" + str(result["poster_error"])[:100])
    if judge_error:
        notes.append("JUDGE_ERROR:" + judge_error[:100])
    issue_note = note_from_issues(copy_issues + poster_issues, consistent)
    if issue_note:
        notes.append(issue_note)
    if consistency and consistency.get("reason"):
        notes.append("C:" + str(consistency["reason"])[:100])
    if result.get("mode") == "e2e":
        notes.append(f"TURNS:{result.get('turns', 0)}")
    if not notes:
        notes.append("OK")

    annotation = {
        "first_round_status": reported_status,
        "latency_sec": round(float(result.get("latency_sec") or 0), 3),
        "copy_verdict": copy_verdict,
        "poster_verdict": poster_verdict,
        "group_pass": passed,
        "note": "; ".join(notes)[:2000],
    }
    evidence = {
        "id": task["id"],
        "mode": result.get("mode"),
        "final_status": final_status,
        "first_round_status": reported_status,
        "copy_verdict": copy_verdict,
        "poster_verdict": poster_verdict,
        "group_pass": passed,
        "consistent": consistent,
        "copy_issues": copy_issues,
        "poster_issues": poster_issues,
        "copy_judge": copy_judge,
        "poster_judge": poster_judge,
        "consistency": consistency,
        "latency_sec": result.get("latency_sec"),
        "first_round_latency_sec": result.get("first_round_latency_sec"),
        "turns": result.get("turns"),
        "copy_mock": bool(result.get("copy_mock")),
        "copy_error": result.get("copy_error", ""),
        "poster": result.get("poster", {}),
        "copy_text": copy_text,
    }
    return annotation, evidence


def summarize(tasks: list[dict], results: list[dict], evidences: list[dict]) -> dict:
    total = len(tasks)
    by_id = {item["id"]: item for item in evidences}
    status_counts = Counter(item["first_round_status"] for item in evidences)
    final_status_counts = Counter(item["final_status"] for item in evidences)
    copy_counts = Counter(item["copy_verdict"] for item in evidences if item.get("copy_verdict"))
    poster_counts = Counter(item["poster_verdict"] for item in evidences if item.get("poster_verdict"))
    group_counts = Counter("true" if item["group_pass"] else "false" for item in evidences)
    consistent_counts = Counter(
        "true" if item.get("consistent") is True else "false" if item.get("consistent") is False else "unknown"
        for item in evidences
    )

    both = [item for item in evidences if item["first_round_status"] == "图文均生成"]
    latencies = [float(item["latency_sec"]) for item in both if item.get("latency_sec") is not None]

    def pct(count: int, denominator: int = total) -> float:
        return round(count / denominator * 100, 1) if denominator else 0.0

    groups = {}
    for group in ("A", "B", "C", "D"):
        items = [item for item in evidences if item["id"].startswith(group)]
        groups[group] = {
            "total": len(items),
            "group_pass": sum(1 for item in items if item["group_pass"]),
            "group_pass_rate": pct(sum(1 for item in items if item["group_pass"]), len(items)),
            "both_generated": sum(1 for item in items if item["first_round_status"] == "图文均生成"),
        }

    products = {}
    for index in ("01", "02", "03", "04", "05"):
        items = [item for item in evidences if item["id"].endswith(index)]
        products[index] = {
            "product": next((task["product"] for task in tasks if task["product_index"] == index), ""),
            "group_pass": sum(1 for item in items if item["group_pass"]),
            "total": len(items),
        }

    return {
        "total": total,
        "first_round_status": dict(status_counts),
        "both_generated_rate": pct(status_counts.get("图文均生成", 0)),
        "final_status": dict(final_status_counts),
        "final_both_generated_rate": pct(final_status_counts.get("图文均生成", 0)),
        "copy_verdict": dict(copy_counts),
        "copy_needs_review": sum(1 for item in evidences if item.get("copy_verdict") is None),
        "copy_pass_rate": pct(sum(copy_counts.get(v, 0) for v in ("可直接发", "小改可发"))),
        "poster_verdict": dict(poster_counts),
        "poster_needs_review": sum(1 for item in evidences if item.get("poster_verdict") is None),
        "poster_pass_rate": pct(sum(poster_counts.get(v, 0) for v in ("可直接发", "小改可发"))),
        "group_pass": dict(group_counts),
        "group_pass_rate": pct(sum(1 for item in evidences if item["group_pass"])),
        "consistency": dict(consistent_counts),
        "latency_median_sec_both_generated": round(statistics.median(latencies), 3) if latencies else None,
        "latency_p90_sec_both_generated": round(_p90(latencies), 3) if latencies else None,
        "latency_sample_size": len(latencies),
        "groups": groups,
        "products": products,
        "verdict_scale": list(VERDICTS),
    }


def _p90(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(0.9 * (len(ordered) - 1)))))
    return ordered[index]


def render_markdown(tasks: list[dict], evidences: list[dict], summary: dict, mode: str) -> str:
    by_id = {item["id"]: item for item in evidences}
    lines = [
        f"# BrandPilot 图文评测报告（{mode}）",
        "",
        f"- 任务数：{summary['total']}",
        f"- 首轮图文均生成率：{summary['both_generated_rate']}%",
        f"- 最终图文均生成率：{summary['final_both_generated_rate']}%",
        f"- 文案通过率：{summary['copy_pass_rate']}%",
        f"- 海报通过率：{summary['poster_pass_rate']}%",
        f"- 整组通过率：{summary['group_pass_rate']}%",
        f"- 图文一致（已判定）：{summary['consistency']}",
        f"- 中位耗时（仅图文均生成）：{summary['latency_median_sec_both_generated']} 秒",
        f"- p90 耗时：{summary['latency_p90_sec_both_generated']} 秒",
        "",
        "## 分组",
        "",
        "| 组 | 题数 | 图文均生成 | 整组通过 | 整组通过率 |",
        "|---|---:|---:|---:|---:|",
    ]
    for group, item in summary["groups"].items():
        lines.append(f"| {group} | {item['total']} | {item['both_generated']} | {item['group_pass']} | {item['group_pass_rate']}% |")
    lines += [
        "",
        "## 分商品",
        "",
        "| 商品 | 通过/题数 |",
        "|---|---:|",
    ]
    for index, item in summary["products"].items():
        lines.append(f"| {index} {item['product']} | {item['group_pass']}/{item['total']} |")
    lines += [
        "",
        "## 逐题",
        "",
        "| id | 平台 | 首轮状态 | 文案 | 海报 | 整组 | 耗时(s) | 备注 |",
        "|---|---|---|---|---|---|---:|---|",
    ]
    for task in tasks:
        item = by_id.get(task["id"], {})
        note = str((item.get("copy_judge") or {}).get("notes") or (item.get("poster_judge") or {}).get("notes") or "")[:80]
        lines.append(
            f"| {task['id']} | {task['platform']} | {item.get('first_round_status', '')} | "
            f"{item.get('copy_verdict', '')} | {item.get('poster_verdict', '')} | "
            f"{'是' if item.get('group_pass') else '否'} | {item.get('latency_sec', '')} | {note} |"
        )
    return "\n".join(lines) + "\n"
