"""Run the BrandPilot 20-task copy+poster evaluation.

Examples (from backend/):
    python -m evaluation.evaluate --mode provider --limit 1 --no-judge
    python -m evaluation.evaluate --mode provider --ids A01,C01
    python -m evaluation.evaluate --mode e2e --start-server --limit 1
    python -m evaluation.evaluate --mode both --start-server
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import traceback
from pathlib import Path

from . import judge
from .config import BACKEND_DIR, DATA_PATH, DEFAULT_BASE_URL, OUTPUT_ROOT, RUNTIME_DIR
from .eval_env import load_eval_env
from .dataio import data_url_for_image, load_tasks, make_run_dir, write_json, write_jsonl
from .report import build_annotation, render_markdown, summarize
from .rules import first_round_status


def _load_environment() -> None:
    sys.path.insert(0, str(BACKEND_DIR))
    from app.environment import load_environment
    load_environment()


def _score(
    tasks: list[dict],
    results: list[dict],
    out_dir: Path,
    *,
    use_judge: bool,
) -> tuple[list[dict], list[dict]]:
    evidences = []
    by_id = {item["id"]: item for item in results}
    for index, task in enumerate(tasks, 1):
        result = by_id[task["id"]]
        copy_judge = None
        poster_judge = None
        consistency = None
        judge_error = ""
        if use_judge:
            print(f"[judge {index}/{len(tasks)}] {task['id']}", flush=True)
            copy_text = result.get("copy_text") or ""
            poster = result.get("poster") or {}
            try:
                if copy_text.strip() and not result.get("copy_mock"):
                    copy_judge = judge.judge_copy(task, copy_text)
            except Exception as exc:  # noqa: BLE001 - keep the run inspectable
                judge_error = f"copy {type(exc).__name__}: {exc}"
                copy_judge = {"error": judge_error}
            try:
                if poster.get("path") and not poster.get("mock") and not poster.get("error"):
                    data_url = data_url_for_image(poster["path"], poster.get("mime"))
                    poster_judge = judge.judge_poster(task, data_url, copy_text)
            except Exception as exc:  # noqa: BLE001 - keep the run inspectable
                judge_error = (judge_error + "; " if judge_error else "") + f"poster {type(exc).__name__}: {exc}"
                poster_judge = {"error": judge_error}
            try:
                if copy_text.strip() and poster_judge and poster_judge.get("ocr_text"):
                    consistency = judge.judge_consistency(task, copy_text, poster_judge["ocr_text"])
            except Exception as exc:  # noqa: BLE001 - consistency is optional evidence
                consistency = {"consistent": False, "reason": f"一致性 judge 失败：{type(exc).__name__}: {exc}"}

        annotation, evidence = build_annotation(task, result, copy_judge, poster_judge, consistency, judge_error=judge_error)
        annotated = copy.deepcopy(task)
        annotated["annotation"] = annotation
        evidences.append(evidence)
        write_json(out_dir / task["id"] / "result.json", result)
        if copy_judge is not None or poster_judge is not None:
            write_json(out_dir / task["id"] / "judge.json", {
                "copy": copy_judge,
                "poster": poster_judge,
                "consistency": consistency,
            })
        # Keep annotated rows in memory; caller writes the JSONL once.
        result["_annotation"] = annotation
        result["_evidence"] = evidence
    return evidences, []


def _run_mode(args, tasks: list[dict], root: Path, mode: str) -> dict:
    mode_dir = root / mode
    mode_dir.mkdir(parents=True, exist_ok=True)
    if mode == "provider":
        from .runner_provider import run_task
        results = []
        for index, task in enumerate(tasks, 1):
            print(f"[provider {index}/{len(tasks)}] {task['id']} {task['product']} {task['platform']}", flush=True)
            results.append(run_task(task, mode_dir / task["id"]))
    elif mode == "e2e":
        from .runner_e2e import run_all
        results = list(run_all(
            tasks,
            mode_dir,
            base_url=args.base_url or None,
            start=args.start_server,
            port=args.port,
            runtime=Path(args.data_dir or RUNTIME_DIR),
            reset_runtime=args.reset_runtime,
        ).values())
    else:
        raise ValueError(mode)

    evidences, _ = _score(tasks, results, mode_dir, use_judge=not args.no_judge)
    annotated = []
    by_id = {item["id"]: item for item in results}
    for task in tasks:
        item = copy.deepcopy(task)
        item["annotation"] = by_id[task["id"]].get("_annotation") or {
            "first_round_status": first_round_status(by_id[task["id"]].get("copy_text"), by_id[task["id"]].get("poster")),
            "latency_sec": by_id[task["id"]].get("latency_sec"),
            "copy_verdict": None,
            "poster_verdict": None,
            "group_pass": None,
            "note": "not scored",
        }
        annotated.append(item)
    write_jsonl(mode_dir / "brandpilot_eval.annotated.jsonl", annotated)
    write_jsonl(mode_dir / "evidence.jsonl", evidences)
    summary = summarize(tasks, results, evidences)
    write_json(mode_dir / "summary.json", summary)
    (mode_dir / "report.md").write_text(render_markdown(tasks, evidences, summary, mode), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="BrandPilot 20-task copy+poster evaluation")
    parser.add_argument("--mode", choices=("provider", "e2e", "both"), default="provider")
    parser.add_argument("--ids", help="逗号分隔的 id，例如 A01,C01")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--data", type=Path, default=DATA_PATH)
    parser.add_argument("--output", type=Path, default=OUTPUT_ROOT)
    parser.add_argument("--no-judge", action="store_true", help="只采集生成结果，不调用 LLM/VLM judge")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--start-server", action="store_true", help="e2e 模式自动启动本地服务")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--data-dir", type=Path, help="e2e 隔离运行目录，默认 evaluation/.runtime/e2e")
    parser.add_argument("--reset-runtime", action="store_true")
    parser.add_argument("--eval-env", type=Path, help="评测模型配置文件，默认 evaluation/eval.env")
    parser.add_argument(
        "--allow-business-env",
        action="store_true",
        help="仅调试用：找不到 eval.env 时允许回退 backend/.env；正式评测不要用",
    )
    args = parser.parse_args()

    eval_config = load_eval_env(args.eval_env, required=not args.allow_business_env)
    args.base_url = os.getenv("EVAL_E2E_BASE_URL") or args.base_url
    print(json.dumps({"eval_model_config": eval_config}, ensure_ascii=False), flush=True)
    if not eval_config.get("loaded") and not args.allow_business_env:
        raise SystemExit("未加载评测专用模型配置；请创建 evaluation/eval.env 或使用 --allow-business-env。")

    _load_environment()
    ids = [item.strip() for item in args.ids.split(",") if item.strip()] if args.ids else None
    tasks = load_tasks(args.data, ids=ids, limit=args.limit)
    if not tasks:
        raise SystemExit("没有匹配的评测任务")

    run_dir = make_run_dir(args.output, args.mode)
    write_json(run_dir / "eval_model_config.json", eval_config)
    print(f"run_dir={run_dir}", flush=True)
    if args.mode == "both":
        _run_mode(args, tasks, run_dir, "provider")
        _run_mode(args, tasks, run_dir, "e2e")
    else:
        _run_mode(args, tasks, run_dir, args.mode)
    print(f"done: {run_dir}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
