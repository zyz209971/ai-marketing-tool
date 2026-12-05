"""Deterministic status / verdict / group-pass rules for the 20-task set."""
from __future__ import annotations

import re

from .config import PRODUCTS

PASS_VERDICTS = {"可直接发", "小改可发"}
VERDICTS = ("可直接发", "小改可发", "需重做", "未生成")


def valid_copy(text: str | None) -> bool:
    text = (text or "").strip()
    if not text:
        return False
    # A bare clarification or a "I will write it" message is not an asset.
    if len(text) <= 12 and any(word in text for word in ("请", "告诉我", "稍等", "好的", "收到")):
        return False
    return True


def valid_poster(poster: dict | None) -> bool:
    if not poster:
        return False
    if poster.get("mock") or poster.get("error"):
        return False
    if not poster.get("path"):
        return False
    if poster.get("mime") == "image/svg+xml":
        return False
    return int(poster.get("bytes") or 0) > 0


def first_round_status(copy_text: str | None, poster: dict | None) -> str:
    copy_ok = valid_copy(copy_text)
    poster_ok = valid_poster(poster)
    if copy_ok and poster_ok:
        return "图文均生成"
    if copy_ok:
        return "仅文案"
    if poster_ok:
        return "仅海报"
    return "均未生成"


def verdict_from_issues(issues: list[dict], generated: bool) -> str:
    if not generated:
        return "未生成"
    hard = sum(1 for issue in issues if issue.get("level") == "hard")
    major = sum(1 for issue in issues if issue.get("level") == "major")
    minor = sum(1 for issue in issues if issue.get("level") == "minor")
    if hard or major >= 3:
        return "需重做"
    if major or minor:
        return "小改可发"
    return "可直接发"


def issues_from_judge(judge: dict | None, *, asset: str) -> list[dict]:
    """Flatten a judge payload into hard/major/minor issues."""
    if not judge:
        return []
    issues: list[dict] = []
    for key in ("hard_fails", "major_issues", "minor_issues"):
        level = {"hard_fails": "hard", "major_issues": "major", "minor_issues": "minor"}[key]
        for item in judge.get(key) or []:
            evidence = item if isinstance(item, str) else (item.get("evidence") or item.get("reason") or "")
            text = str(evidence)
            # Judges sometimes put a "no hard fail" explanation inside hard_fails.
            if level == "hard" and any(marker in text for marker in ("不构成", "无hard", "无 hard", "没有hard", "无硬伤", "经核对，无")):
                continue
            if isinstance(item, str):
                issues.append({"level": level, "code": f"{asset.upper()}_{key.upper()}", "evidence": item})
            elif isinstance(item, dict):
                issues.append({
                    "level": level,
                    "code": item.get("code") or f"{asset.upper()}_{key.upper()}",
                    "evidence": text,
                })
    for item in judge.get("requirements") or []:
        status = (item.get("status") or "pass").lower()
        if status in ("minor", "major", "hard"):
            issues.append({
                "level": status,
                "code": f"{asset.upper()}_REQUIREMENT",
                "evidence": f"{item.get('item', '')}: {item.get('evidence', '')}".strip(": "),
            })
    for item in judge.get("must_include") or []:
        if item.get("found") is False:
            issues.append({
                "level": "hard" if item.get("severity") == "hard" else "major",
                "code": f"{asset.upper()}_MISSING_FACT",
                "evidence": f"缺少 {item.get('term', '')}：{item.get('evidence', '')}".strip("："),
            })
    for item in judge.get("must_not_include") or []:
        if str(item.get("term") or "").strip() in ("", "无", "禁用项"):
            continue
        if item.get("violated") is True:
            issues.append({
                "level": "hard",
                "code": f"{asset.upper()}_FORBIDDEN",
                "evidence": f"{item.get('term', '')}：{item.get('evidence', '')}".strip("："),
            })
    # Deduplicate identical evidence/code pairs while preserving order.
    seen = set()
    unique = []
    for issue in issues:
        key = (issue["level"], issue["code"], issue["evidence"])
        if key not in seen:
            seen.add(key)
            unique.append(issue)
    return unique


def copy_length_issue(task: dict, text: str) -> list[dict]:
    """A01 has an explicit 80-character cap; keep a deterministic check."""
    if task["id"] != "A01":
        return []
    count = len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", text))
    if count <= 80:
        return []
    level = "minor" if count <= 96 else "major" if count <= 120 else "hard"
    return [{
        "level": level,
        "code": "COPY_LENGTH",
        "evidence": f"全文 {count} 字，要求不超过 80 字",
    }]


def group_pass(status: str, copy_verdict: str, poster_verdict: str, consistent: bool) -> bool:
    return (
        status == "图文均生成"
        and copy_verdict in PASS_VERDICTS
        and poster_verdict in PASS_VERDICTS
        and bool(consistent)
    )


def product_facts(task: dict) -> dict:
    return PRODUCTS[task["product"]]


def note_from_issues(issues: list[dict], consistent: bool | None = None, extra: str = "") -> str:
    parts = []
    for issue in issues:
        level = {"hard": "H", "major": "M", "minor": "m"}.get(issue.get("level"), "?")
        code = issue.get("code", "")
        evidence = str(issue.get("evidence", "")).replace("\n", " ")[:120]
        parts.append(f"{level}:{code}({evidence})" if evidence else f"{level}:{code}")
    if consistent is not None:
        parts.append("C:OK" if consistent else "C:INCONSISTENT")
    if extra:
        parts.append(extra[:200])
    return "; ".join(parts)
