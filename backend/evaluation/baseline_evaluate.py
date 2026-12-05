"""Direct-model baseline for the 20-task BrandPilot evaluation.

Copy: one direct DeepSeek chat request using the task prompt + product facts.
Poster: one direct Qwen image request using a simple natural-language prompt.
No RAG, no platform style library, no template A, no structured build_prompt.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

from openai import OpenAI

from .config import BACKEND_DIR, DATA_PATH, EVAL_DIR, OUTPUT_ROOT, PRODUCTS
from .dataio import clean_task_points, load_tasks, make_run_dir, save_image, write_json, write_jsonl
from .eval_env import load_eval_env
from .judge import judge_consistency, judge_copy, judge_poster
from .report import build_annotation, summarize
from .rules import first_round_status


def _load_environment() -> None:
    sys.path.insert(0, str(BACKEND_DIR))
    from app.environment import load_environment
    load_environment()


def _text_client() -> tuple[OpenAI, str]:
    base = os.getenv("EVAL_TEXT_BASE_URL") or os.getenv("QWEN_BASE_URL", "")
    key = os.getenv("EVAL_TEXT_API_KEY") or os.getenv("WORD_API_KEY", "")
    model = os.getenv("COPY_MODEL", "")
    if not base or not key or not model:
        raise RuntimeError("缺少评测文字模型配置（EVAL_TEXT_BASE_URL/EVAL_TEXT_API_KEY/COPY_MODEL）")
    return OpenAI(api_key=key, base_url=base, timeout=180, max_retries=1), model


def baseline_copy_prompt(task: dict) -> str:
    product = PRODUCTS[task["product"]]
    points = clean_task_points(task["product"], task["copy_selling_points"])
    return f"""请完成下面这条营销文案任务。

【任务】
{task['prompt']}

【商品资料】
- 商品名：{task['product']}
- 品牌：{product['brand']}
- 常规价格：{product['price']}
- 分类：{product['category']}
- 商品卖点：{product['selling']}
- 本次可强调的卖点：{points}

【平台】{task['platform']}
【风格】自然平实
【必须包含】{json.dumps(task['must_include'], ensure_ascii=False)}
【禁止出现】{json.dumps(task['must_not_include'] or '无', ensure_ascii=False)}

只输出可直接发布的文案正文，不要解释、不要 markdown 代码块。"""


def baseline_image_prompt(task: dict) -> str:
    product = PRODUCTS[task["product"]]
    points = clean_task_points(task["product"], task["poster_selling_points"])
    return f"""为「{task['product']}」制作一张 {task['platform']} 宣传海报。

商品：{product['brand']} {task['product']}
价格：{product['price']}
卖点：{points}
画面要求：{'；'.join(task['poster_requirements'])}
必须出现的文字：{json.dumps(task['must_include'], ensure_ascii=False)}
禁止出现：{json.dumps(task['must_not_include'] or '无', ensure_ascii=False)}

真实产品摄影质感，商业海报排版，文字清晰可读；不要出现无关文字。"""


def run_baseline(tasks: list[dict], run_dir: Path) -> list[dict]:
    from app.providers import image as image_provider

    client, model = _text_client()
    results = []
    for index, task in enumerate(tasks, 1):
        out_dir = run_dir / task["id"]
        out_dir.mkdir(parents=True, exist_ok=True)
        print(f"[baseline {index}/{len(tasks)}] {task['id']} {task['product']} {task['platform']}", flush=True)
        started = time.perf_counter()
        copy_text = ""
        copy_error = ""
        poster = {}
        poster_error = ""
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "你是品牌营销编辑。只依据给定商品事实写作，不虚构价格、优惠、销量或功效。"},
                    {"role": "user", "content": baseline_copy_prompt(task)},
                ],
                temperature=0.7,
            )
            copy_text = (response.choices[0].message.content or "").strip()
        except Exception as exc:  # noqa: BLE001 - keep the baseline record
            copy_error = f"{type(exc).__name__}: {exc}"
            print(f"[baseline {task['id']}] copy failed: {copy_error}", flush=True)
        try:
            prompt = baseline_image_prompt(task)
            raw = image_provider.generate_image(prompt)
            poster = save_image(raw, out_dir, "poster")
            poster["prompt"] = prompt
            if raw.get("mock"):
                poster["mock"] = True
            if raw.get("error"):
                poster["error"] = raw["error"]
        except Exception as exc:  # noqa: BLE001 - keep the baseline record
            poster_error = f"{type(exc).__name__}: {exc}"
            print(f"[baseline {task['id']}] poster failed: {poster_error}", flush=True)
        result = {
            "id": task["id"],
            "mode": "baseline",
            "product": task["product"],
            "platform": task["platform"],
            "copy_text": copy_text,
            "copy_mock": False,
            "copy_error": copy_error,
            "poster": poster,
            "poster_error": poster_error,
            "latency_sec": round(time.perf_counter() - started, 3),
            "first_round_status": first_round_status(copy_text, poster),
            "turns": 1,
            "copy_selling_points": task["copy_selling_points"],
            "poster_selling_points": task["poster_selling_points"],
            "copy_style_default": task["copy_style_default"],
            "poster_template_default": task["poster_template_default"],
            "baseline_prompt": {
                "copy": baseline_copy_prompt(task),
                "poster": baseline_image_prompt(task),
            },
        }
        write_json(out_dir / "result.json", result)
        results.append(result)
    return results


def score(tasks: list[dict], run_dir: Path, results: list[dict]) -> tuple[list[dict], dict]:
    by_id = {item["id"]: item for item in results}
    evidences = []
    for index, task in enumerate(tasks, 1):
        result = by_id[task["id"]]
        print(f"[baseline judge {index}/{len(tasks)}] {task['id']}", flush=True)
        copy_judge = None
        poster_judge = None
        consistency = None
        judge_error = ""
        try:
            if result.get("copy_text"):
                copy_judge = judge_copy(task, result["copy_text"])
        except Exception as exc:  # noqa: BLE001 - keep the run inspectable
            judge_error = f"copy {type(exc).__name__}: {exc}"
            copy_judge = {"error": judge_error}
        try:
            poster = result.get("poster") or {}
            if poster.get("path") and not poster.get("mock") and not poster.get("error"):
                from .dataio import data_url_for_image
                poster_judge = judge_poster(task, data_url_for_image(poster["path"], poster.get("mime")), result.get("copy_text", ""))
        except Exception as exc:  # noqa: BLE001 - keep the run inspectable
            judge_error = (judge_error + "; " if judge_error else "") + f"poster {type(exc).__name__}: {exc}"
            poster_judge = {"error": judge_error}
        try:
            if result.get("copy_text") and poster_judge and poster_judge.get("ocr_text"):
                consistency = judge_consistency(task, result["copy_text"], poster_judge["ocr_text"])
        except Exception as exc:  # noqa: BLE001 - consistency is optional evidence
            consistency = {"consistent": False, "reason": f"一致性 judge 失败：{type(exc).__name__}: {exc}"}
        annotation, evidence = build_annotation(task, result, copy_judge, poster_judge, consistency, judge_error=judge_error)
        result["_annotation"] = annotation
        result["_evidence"] = evidence
        evidences.append(evidence)
        write_json(run_dir / task["id"] / "judge.json", {
            "copy": copy_judge,
            "poster": poster_judge,
            "consistency": consistency,
        })
    annotated = []
    for task in tasks:
        row = json.loads(json.dumps(task, ensure_ascii=False))
        row["annotation"] = by_id[task["id"]]["_annotation"]
        annotated.append(row)
    write_jsonl(run_dir / "brandpilot_eval.annotated.jsonl", annotated)
    write_jsonl(run_dir / "evidence.jsonl", evidences)
    summary = summarize(tasks, results, evidences)
    write_json(run_dir / "summary.json", summary)
    return evidences, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="BrandPilot direct-model baseline")
    parser.add_argument("--ids", help="逗号分隔 id")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path, default=OUTPUT_ROOT / "baseline")
    parser.add_argument("--data", type=Path, default=DATA_PATH)
    parser.add_argument("--report-dir", type=Path, default=EVAL_DIR / "report")
    args = parser.parse_args()

    eval_config = load_eval_env(required=True)
    _load_environment()
    ids = [item.strip() for item in args.ids.split(",") if item.strip()] if args.ids else None
    tasks = load_tasks(args.data, ids=ids, limit=args.limit)
    run_dir = make_run_dir(args.output, "baseline")
    write_json(run_dir / "eval_model_config.json", eval_config)
    print(f"baseline_run_dir={run_dir}", flush=True)
    results = run_baseline(tasks, run_dir)
    evidences, summary = score(tasks, run_dir, results)
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    from .baseline_report import build_baseline_report
    report = build_baseline_report(tasks, run_dir, args.report_dir)
    print(f"latex: {report}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
