"""Stable paths and product facts for the BrandPilot evaluation set."""
from __future__ import annotations

import os
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVAL_DIR.parent
REPO_ROOT = BACKEND_DIR.parent
DATA_PATH = EVAL_DIR / "data" / "brandpilot_eval.jsonl"
OUTPUT_ROOT = EVAL_DIR / "outputs"
RUNTIME_DIR = EVAL_DIR / ".runtime" / "e2e"

# The five products used by the 20-task set. Values come from 产品知识库.csv.
PRODUCTS = {
    "生椰拿铁": {
        "brand": "瑞幸咖啡经营演示",
        "price": "20元",
        "category": "拿铁",
        "selling": "浓缩咖啡融入椰浆，微甜顺滑",
    },
    "鲜萃轻轻茉莉": {
        "brand": "瑞幸咖啡经营演示",
        "price": "18元",
        "category": "轻乳茶",
        "selling": "茉莉花茶搭配乳基底，花香清爽",
    },
    "抹茶奶酪拿铁": {
        "brand": "瑞幸咖啡经营演示",
        "price": "23元",
        "category": "非咖啡饮品",
        "selling": "抹茶搭配牛奶与奶酪，口感醇厚",
    },
    "标准美式": {
        "brand": "瑞幸咖啡经营演示",
        "price": "16元",
        "category": "美式",
        "selling": "浓缩咖啡加水，带坚果香调",
    },
    "生椰杨枝甘露": {
        "brand": "瑞幸咖啡经营演示",
        "price": "21元",
        "category": "非咖啡饮品",
        "selling": "芒果、西柚搭配椰浆，果香与椰香交融",
    },
}

# A = natural, B = lively. The 20-task set uses A for every item.
COPY_STYLE_MAP = {"A": "natural", "B": "lively"}
COPY_STYLE_LABEL = {"A": "自然平实", "B": "活泼俏皮"}

# A = heytea, B = starbucks, C = chagee. The 20-task set uses A for every item.
TEMPLATE_MAP = {"A": "heytea", "B": "starbucks", "C": "chagee"}
TEMPLATE_LABEL = {
    "A": "喜茶 · 稚趣手绘",
    "B": "星巴克 · 墨绿轻奢",
    "C": "霸王茶姬 · 山林茶韵",
}

PLATFORM_TO_COPY_KEY = {"小红书": "小红书", "抖音图文": "抖音"}
PLATFORM_LABEL = {"小红书": "小红书", "抖音图文": "抖音"}

EVAL_BRAND_ID = "eval-brand"
EVAL_PRODUCT_IDS = {
    "01": "eval-01",
    "02": "eval-02",
    "03": "eval-03",
    "04": "eval-04",
    "05": "eval-05",
}

DEFAULT_COPY_STYLE = "A"
DEFAULT_POSTER_TEMPLATE = "A"
DEFAULT_BASE_URL = os.getenv("EVAL_E2E_BASE_URL", "http://127.0.0.1:8021")
DEFAULT_TIMEOUT = float(os.getenv("EVAL_TIMEOUT", "180"))
DEFAULT_MAX_TURNS = int(os.getenv("EVAL_MAX_TURNS", "6"))
JUDGE_MODEL = os.getenv("EVAL_JUDGE_MODEL", "")
JUDGE_TIMEOUT = float(os.getenv("EVAL_JUDGE_TIMEOUT", "120"))

OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
