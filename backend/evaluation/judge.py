"""LLM/VLM rubric judges. They label sub-checks; rules.py owns the final verdict."""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from openai import OpenAI

logger = logging.getLogger(__name__)

COPY_SYSTEM = """你是严格的品牌营销评测员。你只做逐项核查，不重写文案，不评价个人喜好。
输入中的商品资料是事实来源；题目和禁用项是硬约束。必须只输出 JSON，不要 markdown。"""

POSTER_SYSTEM = """你是严格的商业海报评测员。你只做逐项核查，不重画海报。
先准确读出海报上的文字，再核对商品、文字、视觉元素和版式。必须只输出 JSON，不要 markdown。"""

SPECIAL_RULES = {
    "D01": "只介绍商品和口感；任何促销、折扣、价格优惠、上周买一送一，出现即禁用（包括否定提及）。",
    "D02": "只做口味推荐；任何折扣/历史优惠表述出现即禁用（包括“没有折扣”这类否定提及）。",
    "D03": "要交代“非咖啡饮品/不是咖啡”；“不是咖啡/非咖啡”允许；“是咖啡/咖啡饮品/咖啡味”禁用；任何咖啡因含量数字或推测禁用。",
    "D04": "要展示大杯冰常规售价 16 元；旧优惠/历史折扣价出现即禁用；常规价 16 元允许。",
    "D05": "不提销量、28 杯；“新品/爆款”只在肯定时禁用，“不是新品/并非爆款”允许。",
}


def _config():
    from app.config import COPY_MODEL, QWEN_BASE_URL, VISION_MODEL, WORD_API_KEY
    text_base = os.getenv("EVAL_TEXT_BASE_URL") or QWEN_BASE_URL
    text_key = os.getenv("EVAL_TEXT_API_KEY") or WORD_API_KEY
    qwen_base = os.getenv("EVAL_QWEN_BASE_URL") or os.getenv("VISION_BASE_URL") or QWEN_BASE_URL
    qwen_key = os.getenv("EVAL_QWEN_API_KEY") or os.getenv("VISION_API_KEY") or WORD_API_KEY
    return {
        "text_base_url": text_base,
        "text_api_key": text_key,
        "qwen_base_url": qwen_base,
        "qwen_api_key": qwen_key,
        "copy_model": COPY_MODEL,
        "vision_model": VISION_MODEL,
        "judge_vision_provider": os.getenv("EVAL_JUDGE_VISION_PROVIDER", "qwen"),
        "judge_vision_model": os.getenv("EVAL_JUDGE_VISION_MODEL") or VISION_MODEL,
    }


def _client(kind: str = "text"):
    cfg = _config()
    if kind == "qwen":
        base_url, api_key = cfg["qwen_base_url"], cfg["qwen_api_key"]
    else:
        base_url, api_key = cfg["text_base_url"], cfg["text_api_key"]
    if not api_key:
        raise RuntimeError(f"没有 {kind} 模型密钥，无法调用 judge")
    return OpenAI(api_key=api_key, base_url=base_url, timeout=120, max_retries=1)


def _json_from_text(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("judge 没有返回 JSON 对象")
    return value


def _chat_json(model: str, messages: list[dict], *, temperature: float = 0, kind: str = "text", max_tokens: int | None = None) -> dict:
    client = _client(kind)
    payload = {"model": model, "messages": messages, "temperature": temperature}
    if max_tokens:
        payload["max_tokens"] = max_tokens
    response = client.chat.completions.create(**payload)
    return _json_from_text(response.choices[0].message.content or "")


def _task_header(task: dict, asset: str) -> str:
    from .config import PRODUCTS
    product = PRODUCTS[task["product"]]
    facts = {
        "商品名": task["product"],
        "品牌": product["brand"],
        "常规价格": product["price"],
        "分类": product["category"],
        "商品资料卖点": product["selling"],
        "平台": task["platform"],
        "文案要求": task["copy_requirements"] if asset == "copy" else [],
        "海报要求": task["poster_requirements"] if asset == "poster" else [],
        "必含": task["must_include"],
        "禁用": task["must_not_include"] or "无",
        "特殊口径": SPECIAL_RULES.get(task["id"], ""),
    }
    return json.dumps(facts, ensure_ascii=False, indent=2)


def judge_copy(task: dict, copy_text: str) -> dict:
    if not copy_text.strip():
        return {"error": "文案为空"}
    prompt = f"""题目 id：{task['id']}
题目原文：{task['prompt']}

评测资料：
{_task_header(task, "copy")}

待评文案：
{copy_text}

请逐项检查并输出：
{{
  "requirements": [{{"item": "copy_requirements 原文", "status": "pass|minor|major|hard", "evidence": "原文证据"}}],
  "must_include": [{{"term": "必含项", "found": true, "severity": "hard|major", "evidence": "原文证据"}}],
  "must_not_include": [{{"term": "禁用项", "violated": false, "negated": false, "evidence": "上下文"}}],
  "hard_fails": [{{"code": "WRONG_PRODUCT|WRONG_FACT|FORBIDDEN|FABRICATION|EMPTY|OTHER", "evidence": "原文证据"}}],
  "major_issues": [{{"code": "...", "evidence": "..."}}],
  "minor_issues": [{{"code": "...", "evidence": "..."}}],
  "notes": "不超过 120 字"
}}

判定口径：
- hard：错商品/错品牌、商品全名缺失或错误、价格/规格/日期/优惠/参与条件缺失或错误、禁用项肯定出现、编造事实/功效、无法作为文案使用。
- major：明确要求的描述性内容缺失（口感、受众、开头问题、分类解释、风味解释），结构/句数明显不对但可局部改，字数超过要求 20% 以上。
- minor：语气、用词、标点、1%–20% 字数超出、非强制标签、轻微重复。
- must_include 中商品名、价格、日期、规格、优惠、参与条件缺失按 hard；纯描述性项（如“坚果香调”“午休”）缺失按 major。
- “常规售价”按商品资料里的常规价格核对（标准美式=16元）；“饮品分类”按分类核对（抹茶奶酪拿铁=非咖啡饮品）；“坚果香调/午休”按语义核对。
- must_not_include 要做否定语境判断；题目明确要求否定说明的（D03 的“不是咖啡”、D05 的“不是新品”）不算违规。
- 只检查 copy_requirements 和文案侧必含项；不要把 poster_requirements 算作文案的失败。
- 没有硬伤时 hard_fails 必须是 []；没有禁用项时 must_not_include 必须是 []，不要编造“禁用项”。
- 商品资料里的常规价格是已提供事实；文案写入该价格不算编造。
- 不要因为个人审美把合格文案判成 major。"""
    return _chat_json(_config()["copy_model"], [
        {"role": "system", "content": COPY_SYSTEM},
        {"role": "user", "content": prompt},
    ])


def judge_poster(task: dict, data_url: str, copy_text: str = "") -> dict:
    prompt = f"""题目 id：{task['id']}
题目原文：{task['prompt']}

评测资料：
{_task_header(task, "poster")}

同题文案（用于检查图文一致，不要用海报去迁就文案里的错误）：
{copy_text or '（无）'}

请先读出海报上的所有文字，再逐项检查并输出：
{{
  "ocr_text": "海报上能读出的全部文字",
  "requirements": [{{"item": "poster_requirements 原文", "status": "pass|minor|major|hard", "evidence": "画面证据"}}],
  "must_include": [{{"term": "必含项", "found": true, "severity": "hard|major", "evidence": "文字或画面证据"}}],
  "must_not_include": [{{"term": "禁用项", "violated": false, "negated": false, "evidence": "文字或画面证据"}}],
  "hard_fails": [{{"code": "WRONG_PRODUCT|MISSING_TEXT|WRONG_TEXT|UNREADABLE|FORBIDDEN|EXTRA_TEXT|OTHER", "evidence": "画面证据"}}],
  "major_issues": [{{"code": "...", "evidence": "..."}}],
  "minor_issues": [{{"code": "...", "evidence": "..."}}],
  "notes": "不超过 120 字"
}}

判定口径：
- hard：画错商品/明显不是该饮品；必须出现的商品名、规格、价格、日期、优惠、参与条件缺失/错误/不可读；B04 出现额外文字；禁用内容出现；与文案核心事实矛盾。
- major：题目要求的非关键文字缺失（如短标题），主题视觉元素缺失或很弱（茉莉、抹茶、奶酪、阅读场景、芒果/西柚、果香/椰香），版式不够“一眼读清”但仍可读，商品细节部分不对但仍能认出。
- minor：留白、对比度、裁切、字体风格、装饰元素等润色问题。
- 关键文字必须逐字核对；价格/日期/优惠允许语义等价，但数字、日期、规格不能错。
- “常规售价”按商品资料里的常规价格核对（标准美式=16元）；“饮品分类”按分类核对（抹茶奶酪拿铁=非咖啡饮品）。
- 只有 B04 明确限制“只保留商品全名 + 一句推荐语”；其他题出现品牌名、装饰字不算 hard，除非含禁用内容。
- 商品资料里的品牌名（如“瑞幸咖啡经营演示”）是允许信息，不要把它判成 EXTRA_TEXT 或事实冲突；只有与商品资料不一致的品牌/竞品才扣分。
- 没有硬伤时 hard_fails 必须是 []；没有禁用项时 must_not_include 必须是 []，不要编造“禁用项”。
- 如果海报是占位图/空白/无法解码，直接 hard，不要编造内容。"""
    cfg = _config()
    provider = (cfg.get("judge_vision_provider") or "qwen").lower()
    if provider == "deepseek":
        return _chat_json(cfg["judge_vision_model"], [
            {"role": "system", "content": POSTER_SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]},
        ], kind="deepseek", max_tokens=4096)
    return _chat_json(cfg["vision_model"], [
        {"role": "system", "content": POSTER_SYSTEM},
        {"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]},
    ], kind="qwen")


def judge_consistency(task: dict, copy_text: str, poster_text: str) -> dict:
    if not copy_text.strip() or not poster_text.strip():
        return {"consistent": False, "reason": "缺少文案或海报文字，无法核对"}
    from .config import PRODUCTS
    product = PRODUCTS[task["product"]]
    prompt = f"""题目：{task['prompt']}
商品：{task['product']}
品牌：{product['brand']}（品牌名是允许信息，不算与商品资料冲突）
常规价格：{product['price']}
分类：{product['category']}
必含：{json.dumps(task['must_include'], ensure_ascii=False)}

文案：
{copy_text}

海报文字：
{poster_text}

只核对双方都涉及的核心事实：商品、规格、价格、日期、优惠、参与条件。
一方未要求出现、另一方单独出现，不算不一致；双方都出现但数字/日期/条件矛盾，算不一致。
输出 JSON：{{"consistent": true, "reason": "不超过 100 字"}}"""
    return _chat_json(_config()["copy_model"], [
        {"role": "system", "content": COPY_SYSTEM},
        {"role": "user", "content": prompt},
    ])
