"""Run the improved copy chain only, reusing the existing chain poster images.

Use this when only the copy prompt/constraints changed: poster generation and the
poster judge are unchanged, so there is no need to spend image-generation calls
again.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import traceback
from pathlib import Path

from .config import COPY_STYLE_MAP, EVAL_DIR, PLATFORM_TO_COPY_KEY, PRODUCTS
from .dataio import clean_task_points, load_tasks, make_run_dir, write_json, write_jsonl
from .eval_env import load_eval_env
from .judge import judge_consistency, judge_copy
from .report import build_annotation, summarize
from .rules import first_round_status


def run(source_dir: Path, output_root: Path, tasks: list[dict]) -> tuple[Path, dict]:
    from app import rag
    from app.providers import copywriting

    run_dir = make_run_dir(output_root, "improved-chain")
    results, evidences, annotated = [], [], []
    for index, task in enumerate(tasks, 1):
        print(f"[improved {index}/{len(tasks)}] {task['id']}", flush=True)
        product = PRODUCTS[task["product"]]
        points = clean_task_points(task["product"], task["copy_selling_points"])
        platform_key = PLATFORM_TO_COPY_KEY[task["platform"]]
        task_dir = run_dir / task["id"]
        task_dir.mkdir(parents=True, exist_ok=True)
        source_result = json.loads((source_dir / task["id"] / "result.json").read_text(encoding="utf-8"))
        source_poster = source_result.get("poster") or {}
        source_poster_path = Path(source_poster.get("path", ""))
        if not source_poster_path.is_absolute():
            source_poster_path = (EVAL_DIR.parent / source_poster_path).resolve()
        poster = dict(source_poster)
        if source_poster_path.is_file():
            target = task_dir / source_poster_path.name
            shutil.copy2(source_poster_path, target)
            poster["path"] = str(target)
        else:
            poster["error"] = "source poster missing"

        started = time.perf_counter()
        copy_text = ""
        copy_error = ""
        try:
            query = f"产品：{task['product']}；卖点：{points}；平台：{platform_key}；任务：{task['prompt']}"
            references = rag.search_for_platforms(query, [platform_key], top_k=2)
            copies = copywriting.generate_copy(
                task["product"],
                points,
                product["price"],
                references=references,
                product_context={
                    "product_name": task["product"],
                    "brand": product["brand"],
                    "category": product["category"],
                    "text": points,
                },
                style=COPY_STYLE_MAP[task["copy_style_default"]],
                platform=task["platform"],
                task_prompt=task["prompt"],
                copy_requirements=task["copy_requirements"],
                must_include=task["must_include"],
                must_not_include=task["must_not_include"],
                no_promotion=task["group"] == "D",
            )
            copy_text = (copies.get(platform_key) or "").strip()
        except Exception as exc:  # noqa: BLE001 - keep the run inspectable
            copy_error = f"{type(exc).__name__}: {exc}"
            print(f"[improved {task['id']}] copy failed: {copy_error}", flush=True)

        source_judge = json.loads((source_dir / task["id"] / "judge.json").read_text(encoding="utf-8"))
        copy_judge = None
        judge_error = ""
        try:
            if copy_text:
                copy_judge = judge_copy(task, copy_text)
        except Exception as exc:  # noqa: BLE001
            judge_error = f"copy {type(exc).__name__}: {exc}"
            copy_judge = {"error": judge_error}
        poster_judge = source_judge.get("poster")
        consistency = None
        try:
            if copy_text and poster_judge and poster_judge.get("ocr_text"):
                consistency = judge_consistency(task, copy_text, poster_judge["ocr_text"])
        except Exception as exc:  # noqa: BLE001
            consistency = {"consistent": False, "reason": f"一致性 judge 失败：{type(exc).__name__}: {exc}"}

        result = {
            "id": task["id"],
            "mode": "improved-chain",
            "product": task["product"],
            "platform": task["platform"],
            "copy_text": copy_text,
            "copy_raw_text": copy_text,
            "copy_mock": False,
            "copy_error": copy_error,
            "poster": poster,
            "poster_error": poster.get("error", ""),
            "latency_sec": round(time.perf_counter() - started, 3),
            "first_round_status": first_round_status(copy_text, poster),
            "turns": 1,
            "copy_selling_points": task["copy_selling_points"],
            "poster_selling_points": task["poster_selling_points"],
            "copy_style_default": task["copy_style_default"],
            "poster_template_default": task["poster_template_default"],
        }
        annotation, evidence = build_annotation(task, result, copy_judge, poster_judge, consistency, judge_error=judge_error)
        write_json(task_dir / "result.json", result)
        write_json(task_dir / "judge.json", {"copy": copy_judge, "poster": poster_judge, "consistency": consistency})
        row = json.loads(json.dumps(task, ensure_ascii=False))
        row["annotation"] = annotation
        annotated.append(row)
        results.append(result)
        evidences.append(evidence)

    write_jsonl(run_dir / "evidence.jsonl", evidences)
    write_jsonl(run_dir / "brandpilot_eval.annotated.jsonl", annotated)
    summary = summarize(tasks, results, evidences)
    write_json(run_dir / "summary.json", summary)
    write_json(run_dir / "eval_model_config.json", {
        "copy_model": "deepseek-flash",
        "image_model": "qwen-image-2.1-pro",
        "judge_model": "deepseek-flash",
        "judge_vision_model": "deepseek-flash",
        "note": "copy-only rerun; posters reused from source provider run",
    })
    return run_dir, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run improved copy chain with reused poster images")
    parser.add_argument("--source", type=Path, required=True, help="旧 provider 结果目录")
    parser.add_argument("--output", type=Path, default=EVAL_DIR / "outputs" / "improved-chain")
    parser.add_argument("--data", default=None)
    args = parser.parse_args()
    load_eval_env(required=True)
    tasks = load_tasks() if not args.data else load_tasks(Path(args.data))
    run_dir, summary = run(args.source, args.output, tasks)
    print(f"improved_chain_run_dir={run_dir}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
