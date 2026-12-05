"""Compare the BrandPilot generation chain with a direct same-model baseline."""
from __future__ import annotations

import json
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .config import EVAL_DIR, PRODUCTS
from .export_report import read_json, read_jsonl, host, convert_to_tex

VERDICT_RANK = {"可直接发": 4, "小改可发": 3, "需重做": 2, "未生成": 1, None: 0}


def latest_pipeline_run() -> Path | None:
    roots = list((EVAL_DIR / "outputs").glob("final-both/*/provider"))
    roots += list((EVAL_DIR / "outputs").glob("*/provider"))
    roots = [path for path in roots if (path / "summary.json").is_file()]
    return max(roots, key=lambda path: path.stat().st_mtime) if roots else None


def _rank(value) -> int:
    return VERDICT_RANK.get(value, 0)


def _win(p, b) -> str:
    rp, rb = _rank(p), _rank(b)
    return "链路胜" if rp > rb else "基线胜" if rb > rp else "持平"


def _rate(summary: dict, key: str) -> str:
    value = summary.get(key)
    return "—" if value is None else f"{value}%"


def _seconds(value) -> str:
    return "—" if value is None else f"{value} 秒"


def build_markdown(tasks: list[dict], baseline_dir: Path, pipeline_dir: Path) -> str:
    improved = "improved-chain" in pipeline_dir.as_posix()
    baseline_sum = read_json(baseline_dir / "summary.json", {}) or {}
    pipeline_sum = read_json(pipeline_dir / "summary.json", {}) or {}
    baseline_ev = read_jsonl(baseline_dir / "evidence.jsonl")
    pipeline_ev = read_jsonl(pipeline_dir / "evidence.jsonl")
    b_by = {item["id"]: item for item in baseline_ev}
    p_by = {item["id"]: item for item in pipeline_ev}
    config = read_json(baseline_dir / "eval_model_config.json", {}) or {}

    copy_wins = copy_ties = copy_losses = 0
    poster_wins = poster_ties = poster_losses = 0
    group_wins = group_ties = group_losses = 0
    for task in tasks:
        p = p_by.get(task["id"], {})
        b = b_by.get(task["id"], {})
        cw = _win(p.get("copy_verdict"), b.get("copy_verdict"))
        pw = _win(p.get("poster_verdict"), b.get("poster_verdict"))
        copy_wins += cw == "链路胜"; copy_ties += cw == "持平"; copy_losses += cw == "基线胜"
        poster_wins += pw == "链路胜"; poster_ties += pw == "持平"; poster_losses += pw == "基线胜"
        pg, bg = bool(p.get("group_pass")), bool(b.get("group_pass"))
        group_wins += pg and not bg; group_ties += pg == bg; group_losses += bg and not pg

    title = "# BrandPilot 改进链路 vs 直接调用同模型基线" if improved else "# BrandPilot 生成链路 vs 直接调用同模型基线"
    lines = [
        title,
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- 链路结果：`{pipeline_dir.as_posix()}`",
        f"- 基线结果：`{baseline_dir.as_posix()}`",
        "- 题目：20 题（A/B/C/D 各 5 题）",
        "",
        "## 一、实验设计",
        "",
        "| 项目 | 生成链路 | 直接基线 |",
        "|---|---|---|",
        (
            "| 文案 | 改进后的 copy 链路：任务 prompt/requirements + 单平台生成 + RAG top2 + 硬约束修复 | "
            "直接请求 `deepseek-flash`；只给任务、商品事实、平台、卖点、必含/禁用 |"
            if improved else
            "| 文案 | BrandPilot `copywriting` provider：商品上下文、平台风格、卖点、约束；本次 provider 对比未启用 RAG | "
            "直接请求 `deepseek-flash`；只给任务、商品事实、平台、卖点、必含/禁用 |"
        ),
        (
            "| 海报 | 沿用上一轮链路图片（本次只改文案，生图链路未变） | "
            "直接请求 `qwen-image-2.1-pro`；只给任务、商品事实、画面要求、文字要求 |"
            if improved else
            "| 海报 | 模板 A + `image.build_prompt` 结构化提示词 + 商品上下文 | "
            "直接请求 `qwen-image-2.1-pro`；只给任务、商品事实、画面要求、文字要求 |"
        ),
        "| 模型 | DeepSeek + Qwen | 同一套 DeepSeek + Qwen |",
        "| 评分 | 同一套 judge / H-M-m 规则 | 同一套 judge / H-M-m 规则 |",
        "",
        f"配置：文案 `{config.get('copy_model') or '—'}`（{host(config.get('text_base_url',''))}），"
        f"生图 `{config.get('image_model') or '—'}`（{host(config.get('qwen_base_url',''))}），"
        f"视觉 judge `{config.get('judge_vision_model') or config.get('vision_model') or '—'}`"
        f"（{config.get('judge_vision_provider') or 'qwen'}）。API Key 已省略。",
        "",
        (
            "本次链路只重跑文案；海报沿用上一轮链路已生成图片，因为生图链路未变。"
            "文案链路启用了 RAG top2、把任务硬约束传给模型、单平台生成，并在字数/句数/促销约束不满足时自动修复。"
            if improved else
            "本次“生成链路”取 provider 模式；`runner_provider.py` 传入 `references={}`，因此没有启用 RAG。"
            "RAG 只在 e2e 的 `_copywriter` 链路启用（e2e 文案通过率 85%，与 provider 相同），"
            "所以下面的差异主要来自平台风格提示、双平台合并生成和模板/结构化视觉提示，不能单独归因于 RAG。"
        ),
        "",
        "## 二、核心指标",
        "",
        "| 指标 | 生成链路 | 直接基线 |",
        "|---|---:|---:|",
        f"| 首轮图文均生成率 | {_rate(pipeline_sum, 'both_generated_rate')} | {_rate(baseline_sum, 'both_generated_rate')} |",
        f"| 最终图文均生成率 | {_rate(pipeline_sum, 'final_both_generated_rate')} | {_rate(baseline_sum, 'final_both_generated_rate')} |",
        f"| 文案通过率 | {_rate(pipeline_sum, 'copy_pass_rate')} | {_rate(baseline_sum, 'copy_pass_rate')} |",
        f"| 海报通过率 | {_rate(pipeline_sum, 'poster_pass_rate')} | {_rate(baseline_sum, 'poster_pass_rate')} |",
        f"| 整组通过率 | {_rate(pipeline_sum, 'group_pass_rate')} | {_rate(baseline_sum, 'group_pass_rate')} |",
        f"| 中位耗时 | {_seconds(pipeline_sum.get('latency_median_sec_both_generated'))} | {_seconds(baseline_sum.get('latency_median_sec_both_generated'))} |",
        "",
        "### 逐项胜负",
        "",
        "| 项目 | 链路胜 | 持平 | 基线胜 |",
        "|---|---:|---:|---:|",
        f"| 文案 | {copy_wins} | {copy_ties} | {copy_losses} |",
        f"| 海报 | {poster_wins} | {poster_ties} | {poster_losses} |",
        f"| 整组通过 | {group_wins} | {group_ties} | {group_losses} |",
        "",
        "判定顺序：可直接发 > 小改可发 > 需重做 > 未生成；整组按 `group_pass` 布尔值比较。",
        "",
        "## 三、分组对比",
        "",
        "| 组 | 链路整组通过 | 基线整组通过 |",
        "|---|---:|---:|",
    ]
    for group in ("A", "B", "C", "D"):
        pg = (pipeline_sum.get("groups") or {}).get(group, {})
        bg = (baseline_sum.get("groups") or {}).get(group, {})
        lines.append(f"| {group} | {pg.get('group_pass', 0)}/{pg.get('total', 0)} | {bg.get('group_pass', 0)}/{bg.get('total', 0)} |")

    lines += [
        "",
        "## 四、逐题对比",
        "",
        "| id | 商品 | 链路文案/海报 | 链路整组 | 基线文案/海报 | 基线整组 | 文案胜者 | 海报胜者 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for task in tasks:
        p = p_by.get(task["id"], {})
        b = b_by.get(task["id"], {})
        lines.append(
            f"| {task['id']} | {task['product']} | "
            f"{p.get('copy_verdict') or '待复核'}/{p.get('poster_verdict') or '待复核'} | {'是' if p.get('group_pass') else '否'} | "
            f"{b.get('copy_verdict') or '待复核'}/{b.get('poster_verdict') or '待复核'} | {'是' if b.get('group_pass') else '否'} | "
            f"{_win(p.get('copy_verdict'), b.get('copy_verdict'))} | {_win(p.get('poster_verdict'), b.get('poster_verdict'))} |"
        )

    def issue_counts(evidence: list[dict]) -> Counter:
        counter = Counter()
        for item in evidence:
            for issue in (item.get("copy_issues") or []) + (item.get("poster_issues") or []):
                counter[issue.get("code") or "UNKNOWN"] += 1
        return counter

    p_issues = issue_counts(pipeline_ev)
    b_issues = issue_counts(baseline_ev)
    lines += [
        "",
        "## 五、主要问题",
        "",
        "### 5.1 生成链路",
        "",
    ]
    lines += [f"- `{code}`：{count} 次" for code, count in p_issues.most_common(10)] or ["- 未记录到结构化问题。"]
    lines += ["", "### 5.2 直接基线", ""]
    lines += [f"- `{code}`：{count} 次" for code, count in b_issues.most_common(10)] or ["- 未记录到结构化问题。"]

    lines += [
        "",
        "## 六、结论",
        "",
        f"- 文案：链路胜 {copy_wins} / 持平 {copy_ties} / 基线胜 {copy_losses}；"
        f"链路通过率 {_rate(pipeline_sum, 'copy_pass_rate')}，基线 {_rate(baseline_sum, 'copy_pass_rate')}。",
        f"- 海报：链路胜 {poster_wins} / 持平 {poster_ties} / 基线胜 {poster_losses}；"
        f"链路通过率 {_rate(pipeline_sum, 'poster_pass_rate')}，基线 {_rate(baseline_sum, 'poster_pass_rate')}。",
        f"- 整组：链路胜 {group_wins} / 持平 {group_ties} / 基线胜 {group_losses}；"
        f"链路整组通过率 {_rate(pipeline_sum, 'group_pass_rate')}，基线 {_rate(baseline_sum, 'group_pass_rate')}。",
        (
            "- 改进链路使用 RAG top2、任务硬约束、单平台生成和约束修复；直接基线没有这些。"
            "差异主要反映链路对任务约束的传递与修复能力。"
            if improved else
            "- 直接基线拿到相同的商品事实和题目要求，但没有 RAG 案例、平台风格提示、模板 A 和结构化视觉提示；差异主要反映生成链路的提示词/检索/模板增益。"
        ),
        "- LLM/VLM judge 为自动评分，关键样本仍应人工复核；本次每条任务只生成一次。",
        "",
        "## 七、限制",
        "",
        "- 基线为单次调用，没有多轮补答；正式链路 provider 也是单次生成。",
        "- 生图模型、尺寸、随机性可能带来单次波动；重复 3 次可估计稳定性。",
        "- 图片版式/视觉主题以 judge 判断为主，建议对关键海报人工抽检。",
        "- 报告只输出 LaTeX；Overleaf 请使用 XeLaTeX 编译。",
        "",
    ]
    return "\n".join(lines)


def build_baseline_report(tasks: list[dict], baseline_dir: Path, report_dir: Path, pipeline_dir: Path | None = None) -> Path:
    """Build the LaTeX-only comparison report."""
    pipeline_dir = pipeline_dir or latest_pipeline_run()
    if not pipeline_dir:
        raise RuntimeError("找不到可对比的 provider 运行结果；请先跑 --mode provider 或 --mode both")
    markdown = build_markdown(tasks, baseline_dir, pipeline_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    temp_dir = EVAL_DIR / ".runtime"
    temp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", prefix="baseline_report_", dir=temp_dir,
        encoding="utf-8", delete=False,
    ) as fh:
        fh.write(markdown)
        temp_md = Path(fh.name)
    tex_path = report_dir / "baseline_evaluation.tex"
    try:
        convert_to_tex(temp_md, tex_path)
    finally:
        temp_md.unlink(missing_ok=True)
    return tex_path


if __name__ == "__main__":
    import argparse

    from .dataio import load_tasks

    parser = argparse.ArgumentParser(description="导出链路的直接同模型基线 LaTeX 报告")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--pipeline", type=Path, help="生成链路的 provider 结果目录；默认取最新")
    parser.add_argument("--report-dir", type=Path, default=EVAL_DIR / "report")
    args = parser.parse_args()
    print(build_baseline_report(load_tasks(), args.baseline, args.report_dir, args.pipeline))
