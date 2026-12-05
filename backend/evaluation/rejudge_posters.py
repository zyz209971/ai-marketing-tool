"""Re-run poster judgment + consistency for saved runs with the configured VLM."""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

from .dataio import data_url_for_image, load_tasks, write_json, write_jsonl
from .eval_env import load_eval_env
from .judge import judge_consistency, judge_poster
from .report import build_annotation, summarize


def rejudge(run_dir: Path, tasks: list[dict], *, ids: set[str] | None = None, retries: int = 1) -> None:
    all_tasks = tasks
    if ids:
        tasks = [task for task in tasks if task["id"] in ids]
    config_path = run_dir / "eval_model_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    if not config and (run_dir.parent / "eval_model_config.json").is_file():
        config_path = run_dir.parent / "eval_model_config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
    results = []
    for task in tasks:
        result_path = run_dir / task["id"] / "result.json"
        if result_path.is_file():
            results.append(json.loads(result_path.read_text(encoding="utf-8")))
    evidence_path = run_dir / "evidence.jsonl"
    evidence = [json.loads(line) for line in evidence_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_id = {item["id"]: item for item in evidence}

    for index, task in enumerate(tasks, 1):
        result = next((item for item in results if item["id"] == task["id"]), None)
        if not result:
            continue
        print(f"[rejudge {index}/{len(tasks)}] {task['id']}", flush=True)
        judge_path = run_dir / task["id"] / "judge.json"
        judge_data = json.loads(judge_path.read_text(encoding="utf-8")) if judge_path.is_file() else {}
        copy_judge = judge_data.get("copy")
        poster_judge = judge_data.get("poster")
        consistency = judge_data.get("consistency")
        poster = result.get("poster") or {}
        if poster.get("path") and not poster.get("mock") and not poster.get("error"):
            last_error = None
            for attempt in range(max(1, retries)):
                try:
                    poster_judge = judge_poster(
                        task,
                        data_url_for_image(poster["path"], poster.get("mime")),
                        result.get("copy_text", ""),
                    )
                    consistency = judge_consistency(task, result.get("copy_text", ""), poster_judge.get("ocr_text", ""))
                    last_error = None
                    break
                except Exception as exc:  # noqa: BLE001 - retry malformed JSON
                    last_error = exc
                    print(f"[rejudge {task['id']}] attempt {attempt + 1} failed: {type(exc).__name__}: {exc}", flush=True)
                    time.sleep(2)
            if last_error is not None:
                poster_judge = {"error": f"{type(last_error).__name__}: {last_error}"}
                consistency = None
        annotation, ev = build_annotation(task, result, copy_judge, poster_judge, consistency)
        by_id[task["id"]] = ev
        write_json(judge_path, {"copy": copy_judge, "poster": poster_judge, "consistency": consistency})

    ordered = [by_id[task["id"]] for task in all_tasks if task["id"] in by_id]
    write_jsonl(evidence_path, ordered)
    annotated_path = run_dir / "brandpilot_eval.annotated.jsonl"
    if annotated_path.is_file():
        annotated = [json.loads(line) for line in annotated_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for row in annotated:
            if row["id"] in by_id:
                row["annotation"] = by_id[row["id"]].get("annotation") if "annotation" in by_id[row["id"]] else None
        # evidence carries final verdicts; rebuild minimal annotation for each row
        for row in annotated:
            ev = by_id.get(row["id"])
            if ev:
                row["annotation"] = {
                    "first_round_status": ev["first_round_status"],
                    "latency_sec": ev["latency_sec"],
                    "copy_verdict": ev["copy_verdict"],
                    "poster_verdict": ev["poster_verdict"],
                    "group_pass": ev["group_pass"],
                    "note": "",
                }
        write_jsonl(annotated_path, annotated)
    summary = summarize(all_tasks, [r for r in results if r["id"] in by_id], ordered)
    write_json(run_dir / "summary.json", summary)
    if config:
        config["judge_vision_provider"] = "deepseek"
        config["judge_vision_model"] = "deepseek-flash"
        write_json(config_path, config)
    print(json.dumps({k: summary.get(k) for k in ("copy_verdict", "poster_verdict", "copy_needs_review", "poster_needs_review", "group_pass_rate")}, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-run poster judge for saved evaluation runs")
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--ids", help="逗号分隔的 id，只重跑这些题")
    parser.add_argument("--retries", type=int, default=2)
    args = parser.parse_args()
    load_eval_env(required=True)
    tasks = load_tasks()
    ids = {item.strip() for item in args.ids.split(",") if item.strip()} if args.ids else None
    for run in args.runs:
        print(f"=== {run} ===", flush=True)
        rejudge(run, tasks, ids=ids, retries=max(1, args.retries))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
