"""Load the evaluation-only model API and override app model settings.

Priority for evaluation:
  evaluation/eval.env  >  EVAL_* process env  >  business backend/.env

The override is applied before app.config is imported, so every provider/judge
call in provider and e2e modes uses the evaluation endpoint.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_ENV_FILE = EVAL_DIR / "eval.env"


def _pick(values: dict, key: str, default: str = "") -> str:
    value = values.get(key)
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip()


def load_eval_env(path: str | Path | None = None, *, required: bool = False) -> dict:
    """Load eval.env and rewrite the model-related process env vars.

    Returns a small non-secret summary for logging.
    """
    selected = Path(path or os.getenv("EVAL_ENV_FILE") or DEFAULT_ENV_FILE).expanduser()
    if not selected.is_absolute():
        selected = (EVAL_DIR / selected).resolve()
    file_values = {}
    if selected.is_file():
        file_values = {
            str(k).lstrip("\ufeff"): v
            for k, v in dotenv_values(selected, interpolate=False).items()
            if v is not None
        }

    # Process-level EVAL_* values can override the file for CI/one-off runs.
    def value(name: str, default: str = "") -> str:
        return str(os.getenv(name) or file_values.get(name) or default).strip()

    text_base = value("EVAL_TEXT_BASE_URL")
    text_key = value("EVAL_TEXT_API_KEY")
    qwen_base = value("EVAL_QWEN_BASE_URL")
    qwen_key = value("EVAL_QWEN_API_KEY")
    if required and (not text_base or not text_key):
        raise RuntimeError(
            f"评测模型配置不完整：请在 {selected} 填写 EVAL_TEXT_BASE_URL、EVAL_TEXT_API_KEY，"
            "或设置同名环境变量。"
        )
    if required and (not qwen_base or not qwen_key):
        raise RuntimeError(
            f"评测模型配置不完整：请在 {selected} 填写 EVAL_QWEN_BASE_URL、EVAL_QWEN_API_KEY，"
            "或设置同名环境变量。"
        )

    if not text_base or not text_key or not qwen_base or not qwen_key:
        return {
            "loaded": False,
            "path": str(selected),
            "note": "未找到完整的评测模型配置，回退到 backend/.env",
        }

    copy_model = value("EVAL_COPY_MODEL") or value("EVAL_AGENT_MODEL")
    agent_model = value("EVAL_AGENT_MODEL") or copy_model
    image_model = value("EVAL_IMAGE_MODEL")
    missing = [name for name, val in (("EVAL_COPY_MODEL", copy_model), ("EVAL_IMAGE_MODEL", image_model)) if not val]
    if missing:
        raise RuntimeError(
            f"评测模型配置缺少：{', '.join(missing)}；请填写 {selected} 或使用 --allow-business-env 调试。"
        )
    vision_model = value("EVAL_VISION_MODEL")
    judge_vision_provider = value("EVAL_JUDGE_VISION_PROVIDER") or "qwen"
    judge_vision_model = value("EVAL_JUDGE_VISION_MODEL") or vision_model
    intent_model = value("EVAL_INTENT_MODEL") or copy_model
    embed_model = value("EVAL_EMBED_MODEL")
    embed_dimensions = value("EVAL_EMBED_DIMENSIONS") or "1024"
    judge_model = value("EVAL_JUDGE_MODEL") or copy_model
    image_base = value("EVAL_IMAGE_BASE_URL") or qwen_base
    image_key = value("EVAL_IMAGE_API_KEY") or qwen_key
    embed_base = value("EVAL_EMBED_BASE_URL") or qwen_base
    embed_key = value("EVAL_EMBED_API_KEY") or qwen_key

    # Text providers (copywriting, campaign, agent intent) read QWEN_BASE_URL /
    # WORD_API_KEY, so point those at the DeepSeek-compatible text endpoint.
    # Image/vision/embedding use the Qwen endpoint below.
    overrides = {
        "QWEN_BASE_URL": text_base,
        "AGENT_BASE_URL": text_base,
        "WORD_API_KEY": text_key,
        "QWEN_API_KEY": text_key,
        "AGENT_API_KEY": text_key,
        "COPY_MODEL": copy_model or "",
        "AGENT_MODEL": agent_model or "",
        "INTENT_MODEL": intent_model or "",
        "EVAL_JUDGE_MODEL": judge_model or "",
        "EVAL_TEXT_BASE_URL": text_base,
        "EVAL_TEXT_API_KEY": text_key,
        "IMAGE_BASE_URL": image_base,
        "IMAGE_API_KEY": image_key,
        "IMAGE_MODEL": image_model or "",
        "VISION_BASE_URL": qwen_base,
        "VISION_API_KEY": qwen_key,
        "VISION_MODEL": vision_model or "",
        "EVAL_JUDGE_VISION_PROVIDER": judge_vision_provider,
        "EVAL_JUDGE_VISION_MODEL": judge_vision_model or "",
        "EMBED_BASE_URL": embed_base,
        "EMBED_API_KEY": embed_key if embed_model else "",
        "EMBED_MODEL": embed_model,
        "EMBED_DIMENSIONS": embed_dimensions,
        "EVAL_QWEN_BASE_URL": qwen_base,
        "EVAL_QWEN_API_KEY": qwen_key,
        "USE_MOCK": "false",
    }
    os.environ.update(overrides)
    e2e_base = value("EVAL_E2E_BASE_URL")
    if e2e_base:
        os.environ["EVAL_E2E_BASE_URL"] = e2e_base

    return {
        "loaded": True,
        "path": str(selected),
        "text_base_url": text_base,
        "text_key_set": bool(text_key),
        "qwen_base_url": qwen_base,
        "qwen_key_set": bool(qwen_key),
        "copy_model": copy_model,
        "agent_model": agent_model,
        "image_model": image_model,
        "vision_model": vision_model,
        "judge_vision_provider": judge_vision_provider,
        "judge_vision_model": judge_vision_model,
        "judge_model": judge_model,
        "embed_model": embed_model,
        "embed_dimensions": embed_dimensions,
        "image_key_set": bool(image_key),
    }
