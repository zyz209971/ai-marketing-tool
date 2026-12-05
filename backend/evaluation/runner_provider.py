"""Generation-capability runner: call the copy/image providers directly."""
from __future__ import annotations

import time
from pathlib import Path

from .config import COPY_STYLE_MAP, PLATFORM_TO_COPY_KEY, TEMPLATE_MAP, PRODUCTS
from .dataio import clean_task_points, save_image


def _product_context(task: dict, points: str) -> dict:
    product = PRODUCTS[task["product"]]
    return {
        "product_name": task["product"],
        "brand": product["brand"],
        "category": product["category"],
        "text": points,
    }


def run_task(task: dict, out_dir: Path) -> dict:
    from app.marketing_agent.style_templates import apply_template
    from app.providers import copywriting, image

    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    style = COPY_STYLE_MAP[task["copy_style_default"]]
    template = TEMPLATE_MAP[task["poster_template_default"]]
    product = PRODUCTS[task["product"]]
    copy_points = clean_task_points(task["product"], task["copy_selling_points"])
    poster_points = clean_task_points(task["product"], task["poster_selling_points"])

    copy_error = ""
    copy_text = ""
    copy_raw_text = ""
    copy_mock = bool(copywriting.USE_MOCK)
    try:
        platform_key = PLATFORM_TO_COPY_KEY[task["platform"]]
        references = {}
        try:
            from app import rag
            query = f"产品：{task['product']}；卖点：{copy_points}；平台：{platform_key}；任务：{task['prompt']}"
            references = rag.search_for_platforms(query, [platform_key], top_k=2)
        except Exception:
            references = {}
        copies = copywriting.generate_copy(
            task["product"],
            copy_points,
            product["price"],
            references=references,
            product_context=_product_context(task, copy_points),
            style=style,
            platform=task["platform"],
            task_prompt=task["prompt"],
            copy_requirements=task["copy_requirements"],
            must_include=task["must_include"],
            must_not_include=task["must_not_include"],
            no_promotion=task["group"] == "D",
        )
        copy_text = (copies.get(platform_key) or "").strip()
        if not copy_text:
            copy_text = "\n\n".join(f"【{k}】\n{v}" for k, v in copies.items())
        # generate_copy catches provider errors and silently returns its mock text.
        if copy_text and copy_text == copywriting._mock_copy(
            task["product"], copy_points, product["price"]
        ).get(platform_key):
            copy_mock = True
        copy_raw_text = copy_text
        if copy_mock:
            copy_text = ""
    except Exception as exc:  # noqa: BLE001 - capture provider failure in the record
        copy_error = f"{type(exc).__name__}: {exc}"

    poster_error = ""
    poster = {}
    try:
        parsed = apply_template(template, task["product"])
        prompt = image.build_prompt(
            parsed,
            task["product"],
            poster_points,
            product["price"],
            _product_context(task, poster_points),
        )
        poster_raw = image.generate_image(prompt)
        poster = save_image(poster_raw, out_dir, "poster")
        poster["prompt"] = prompt
        if poster_raw.get("mock"):
            poster["mock"] = True
        if poster_raw.get("error"):
            poster["error"] = poster_raw["error"]
    except Exception as exc:  # noqa: BLE001 - capture provider failure in the record
        poster_error = f"{type(exc).__name__}: {exc}"

    elapsed = round(time.perf_counter() - started, 3)
    return {
        "id": task["id"],
        "mode": "provider",
        "product": task["product"],
        "platform": task["platform"],
        "copy_text": copy_text,
        "copy_raw_text": copy_raw_text,
        "copy_mock": copy_mock,
        "copy_error": copy_error,
        "poster": poster,
        "poster_error": poster_error,
        "latency_sec": elapsed,
        "turns": 1,
        "copy_selling_points": task["copy_selling_points"],
        "poster_selling_points": task["poster_selling_points"],
        "copy_style_default": task["copy_style_default"],
        "poster_template_default": task["poster_template_default"],
    }
