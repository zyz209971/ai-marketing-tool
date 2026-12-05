"""Build the combined Markdown report and convert it to LaTeX with pandoc."""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .config import DATA_PATH, EVAL_DIR, PRODUCTS
from .dataio import load_tasks


def read_json(path: Path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def host(url: str) -> str:
    try:
        return urlsplit(url).netloc or url
    except Exception:
        return url


def mode_data(run_dir: Path, mode: str) -> dict:
    base = run_dir / mode
    if not base.is_dir():
        base = run_dir
    return {
        "dir": base,
        "summary": read_json(base / "summary.json", {}),
        "evidence": read_jsonl(base / "evidence.jsonl"),
        "exists": base.is_dir(),
    }


def verdict_pass(value: str | None) -> bool:
    return value in ("可直接发", "小改可发")


def final_latency_median(evidence: list[dict]) -> float | None:
    values = [
        float(item["latency_sec"])
        for item in evidence
        if item.get("final_status") == "图文均生成" and item.get("latency_sec") is not None
    ]
    return round(statistics.median(values), 3) if values else None


def issue_counter(evidence: list[dict], key: str) -> Counter:
    counter = Counter()
    for item in evidence:
        for issue in item.get(key) or []:
            code = issue.get("code") or "UNKNOWN"
            counter[code] += 1
    return counter


def build_markdown(run_dir: Path, tasks: list[dict], report_dir: Path) -> str:
    provider = mode_data(run_dir, "provider")
    e2e = mode_data(run_dir, "e2e")
    p_sum, e_sum = provider["summary"], e2e["summary"]
    p_ev, e_ev = provider["evidence"], e2e["evidence"]
    p_by = {item["id"]: item for item in p_ev}
    e_by = {item["id"]: item for item in e_ev}
    config = read_json(run_dir / "eval_model_config.json", {}) or {}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    p_group = p_sum.get("groups", {})
    e_group = e_sum.get("groups", {})
    p_products = p_sum.get("products", {})
    e_products = e_sum.get("products", {})

    def rate(summary: dict, key: str) -> str:
        value = summary.get(key)
        return "—" if value is None else f"{value}%"

    def verdict_dist(summary: dict, key: str) -> str:
        data = summary.get(key) or {}
        return " / ".join(f"{k} {v}" for k, v in data.items()) or "—"

    def seconds(value) -> str:
        return "—" if value is None else f"{value} 秒"

    def verdict(value) -> str:
        return "待复核" if value is None else value

    lines = [
        "# BrandPilot 社交平台图文宣传评测报告",
        "",
        f"- 生成时间：{now}",
        f"- 运行目录：`{run_dir.as_posix()}`",
        "- 评测题目：20 题（A/B/C/D 各 5 题）",
        "- 评测口径：首轮状态只看第一次响应；最终状态看固定补答完成后的文案/海报",
        "",
        "## 一、评测配置",
        "",
        "| 项目 | 配置 |",
        "|---|---|",
        f"| 文案 / Agent / 文案 judge | `{config.get('copy_model') or '—'}`（DeepSeek，`{host(config.get('text_base_url',''))}`） |",
        f"| 生图 | `{config.get('image_model') or '—'}`（Qwen，`{host(config.get('qwen_base_url',''))}`） |",
        f"| 视觉 judge | `{config.get('judge_vision_model') or config.get('vision_model') or '—'}`（{config.get('judge_vision_provider') or 'Qwen'}） |",
        f"| Embedding | `{config.get('embed_model') or '—'}` / {config.get('embed_dimensions') or '—'} 维 |",
        "| API Key | 已从报告中省略 |",
        "",
        "说明：DeepSeek 与 Qwen 使用独立 API；生图/Embedding 走 Qwen 端点，海报 judge 使用 DeepSeek-Flash 视觉输入以保持两边同一 judge。",
        "",
        "## 二、核心结果",
        "",
        "| 指标 | 生成能力（provider） | 产品端到端（e2e） |",
        "|---|---:|---:|",
        f"| 首轮图文均生成率 | {rate(p_sum, 'both_generated_rate')} | {rate(e_sum, 'both_generated_rate')} |",
        f"| 最终图文均生成率 | {rate(p_sum, 'final_both_generated_rate')} | {rate(e_sum, 'final_both_generated_rate')} |",
        f"| 文案通过率（可直接发+小改） | {rate(p_sum, 'copy_pass_rate')} | {rate(e_sum, 'copy_pass_rate')} |",
        f"| 海报通过率（可直接发+小改） | {rate(p_sum, 'poster_pass_rate')} | {rate(e_sum, 'poster_pass_rate')} |",
        f"| 整组通过率 | {rate(p_sum, 'group_pass_rate')} | {rate(e_sum, 'group_pass_rate')} |",
        f"| 中位耗时（首轮图文均生成） | {seconds(p_sum.get('latency_median_sec_both_generated'))} | {seconds(e_sum.get('latency_median_sec_both_generated'))} |",
        f"| 最终完成中位耗时 | {seconds(p_sum.get('latency_median_sec_both_generated'))} | {seconds(final_latency_median(e_ev))} |",
        "",
        "文案判定分布：",
        f"- provider：{verdict_dist(p_sum, 'copy_verdict')}",
        f"- e2e：{verdict_dist(e_sum, 'copy_verdict')}",
        "",
        "海报判定分布：",
        f"- provider：{verdict_dist(p_sum, 'poster_verdict')}",
        f"- e2e：{verdict_dist(e_sum, 'poster_verdict')}",
        "",
        "## 三、分组结果",
        "",
        "| 组 | 题数 | provider 图文均生成 | provider 整组通过 | e2e 图文均生成 | e2e 整组通过 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for group in ("A", "B", "C", "D"):
        pg = p_group.get(group, {})
        eg = e_group.get(group, {})
        lines.append(
            f"| {group} | {pg.get('total', eg.get('total', 0))} | {pg.get('both_generated', 0)} | "
            f"{pg.get('group_pass', 0)} | {eg.get('both_generated', 0)} | {eg.get('group_pass', 0)} |"
        )

    lines += [
        "",
        "## 四、商品维度",
        "",
        "| 商品 | provider 整组通过 | e2e 整组通过 |",
        "|---|---:|---:|",
    ]
    for index in ("01", "02", "03", "04", "05"):
        product = PRODUCTS.get(next((t["product"] for t in tasks if t["product_index"] == index), ""), {})
        name = next((t["product"] for t in tasks if t["product_index"] == index), index)
        p_item = p_products.get(index, {})
        e_item = e_products.get(index, {})
        lines.append(f"| {index} {name} | {p_item.get('group_pass', 0)}/{p_item.get('total', 0)} | {e_item.get('group_pass', 0)}/{e_item.get('total', 0)} |")

    lines += [
        "",
        "## 五、逐题对照",
        "",
        "### 5.1 生成能力（provider）",
        "",
        "| id | 平台 | 商品 | 首轮状态 | 文案 | 海报 | 整组 |",
        "|---|---|---|---|---|---|---|",
    ]
    for task in tasks:
        p = p_by.get(task["id"], {})
        lines.append(
            f"| {task['id']} | {task['platform']} | {task['product']} | "
            f"{p.get('first_round_status', '—')} | {verdict(p.get('copy_verdict'))} | "
            f"{verdict(p.get('poster_verdict'))} | {'是' if p.get('group_pass') else '否'} |"
        )
    lines += [
        "",
        "### 5.2 产品端到端（e2e）",
        "",
        "| id | 商品 | 首轮状态 | 最终状态 | 文案 | 海报 | 整组 | 轮数 |",
        "|---|---|---|---|---|---|---|---:|",
    ]
    for task in tasks:
        e = e_by.get(task["id"], {})
        lines.append(
            f"| {task['id']} | {task['product']} | {e.get('first_round_status', '—')} | "
            f"{e.get('final_status', '—')} | {verdict(e.get('copy_verdict'))} | "
            f"{verdict(e.get('poster_verdict'))} | {'是' if e.get('group_pass') else '否'} | "
            f"{e.get('turns', '—')} |"
        )

    p_issues = issue_counter(p_ev, "copy_issues") + issue_counter(p_ev, "poster_issues")
    e_issues = issue_counter(e_ev, "copy_issues") + issue_counter(e_ev, "poster_issues")
    lines += [
        "",
        "## 六、主要问题",
        "",
        "### 6.1 生成能力（provider）",
        "",
    ]
    if p_issues:
        for code, count in p_issues.most_common(12):
            lines.append(f"- `{code}`：{count} 次")
    else:
        lines.append("- 未记录到结构化问题。")
    lines += ["", "### 6.2 产品端到端（e2e）", ""]
    if e_issues:
        for code, count in e_issues.most_common(12):
            lines.append(f"- `{code}`：{count} 次")
    else:
        lines.append("- 未记录到结构化问题。")

    e_clarify = sum(1 for item in e_ev if item.get("first_round_status") != "图文均生成")
    lines += [
        "",
        "### 6.3 关键观察",
        "",
        f"- e2e 首轮未直接产出图文：{e_clarify}/{len(e_ev) or len(tasks)} 题；当前产品会先追问模板/卖点，"
        "因此首轮生成率不能直接等同于最终内容质量。",
        f"- e2e 最终图文均生成：{e_sum.get('final_both_generated_rate', '—')}%；"
        f"provider 最终图文均生成：{p_sum.get('final_both_generated_rate', '—')}%。",
        "- LLM/VLM judge 为自动评分，适合发现系统性问题和排序；所有“需重做”样本仍建议人工复核。",
        "- 本次每个任务只跑一轮；重复 3 轮可进一步估计稳定性，但成本约为 3 倍。",
        "",
        "## 七、口径与限制",
        "",
        "- `first_round_status`：只检查首轮响应后是否已有有效文案/海报；追问不算产出。",
        "- `copy_verdict` / `poster_verdict`：按 H（硬伤）/ M（中问题）/ m（小问题）聚合；"
        "H≥1 或 M≥3 判需重做，存在 M/m 判小改，零问题判可直接发。",
        "- `group_pass`：最终文案与海报均生成、两项均达到可直接发/小改可发、且核心事实一致。",
        "- 复杂视觉要求（阅读场景、主题元素）仍以 judge 判断为主，建议对关键样本人工抽检。",
        "- 评测使用独立 `evaluation/eval.env`，不读取业务 `.env` 的模型 Key；报告中不包含 Key。",
        "- Overleaf 编译：请将 Compiler 设为 **XeLaTeX**；不要使用 pdfLaTeX，否则 ctexart 会报 Fandol/unisong 字体缺失。",
        "",
    ]
    return "\n".join(lines)


def convert_to_tex(markdown_path: Path, tex_path: Path) -> None:
    pandoc = shutil.which("pandoc")
    if not pandoc:
        raise RuntimeError("未找到 pandoc，无法从 Markdown 生成 LaTeX")
    header = r"\usepackage{booktabs}" + "\n" + r"\usepackage{longtable}" + "\n" + r"\usepackage{array}"
    result = subprocess.run(
        [
            pandoc,
            str(markdown_path),
            "--from=gfm",
            "--to=latex",
            "--standalone",
            "--metadata", "title=BrandPilot 社交平台图文宣传评测报告",
            "--variable", "documentclass=ctexart",
            "--variable", "geometry:margin=2cm",
            "--variable", "header-includes=" + header,
            "--output", str(tex_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise RuntimeError(f"pandoc 转换失败：{result.stderr or result.stdout}")

    # Help Overleaf/TeX editors pick the only compiler that works for ctexart
    # with Chinese text in this report.
    tex = tex_path.read_text(encoding="utf-8")
    prefix = "% !TeX program = xelatex\n% Overleaf: Menu -> Compiler -> XeLaTeX (do not use pdfLaTeX)\n"
    if not tex.startswith("% !TeX program"):
        tex_path.write_text(prefix + tex, encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="导出 BrandPilot 评测 Markdown + LaTeX 报告")
    parser.add_argument("--run", type=Path, required=True, help="--mode both 生成的运行目录")
    parser.add_argument("--report-dir", type=Path, default=EVAL_DIR / "report")
    parser.add_argument("--data", type=Path, default=DATA_PATH)
    args = parser.parse_args()

    tasks = load_tasks(args.data)
    args.report_dir.mkdir(parents=True, exist_ok=True)
    markdown = build_markdown(args.run, tasks, args.report_dir)
    md_path = args.report_dir / "brandpilot_evaluation_report.md"
    tex_path = args.report_dir / "brandpilot_evaluation_report.tex"
    md_path.write_text(markdown, encoding="utf-8", newline="\n")
    convert_to_tex(md_path, tex_path)
    print(f"markdown: {md_path}")
    print(f"latex:    {tex_path}")


if __name__ == "__main__":
    main()
