"""Read tasks, write run artifacts, and normalize provider image payloads."""
from __future__ import annotations

import base64
import json
import mimetypes
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from .config import DATA_PATH, PRODUCTS


def load_tasks(path: Path = DATA_PATH, ids: list[str] | None = None, limit: int | None = None) -> list[dict]:
    tasks = []
    with path.open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                task = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no} 不是合法 JSON：{exc}") from exc
            _validate_task(task, line_no)
            tasks.append(task)
    if ids:
        wanted = set(ids)
        tasks = [task for task in tasks if task["id"] in wanted]
    if limit is not None:
        tasks = tasks[:limit]
    return tasks


def _validate_task(task: dict, line_no: int) -> None:
    required = {
        "id", "seq", "group", "platform", "product", "task_type", "prompt",
        "copy_requirements", "poster_requirements", "copy_selling_points",
        "poster_selling_points", "copy_style_default", "poster_template_default",
        "must_include", "must_not_include", "verdict_scale", "annotation",
    }
    missing = sorted(required - set(task))
    if missing:
        raise ValueError(f"第 {line_no} 行缺少字段：{', '.join(missing)}")
    if task["product"] not in PRODUCTS:
        raise ValueError(f"{task['id']} 的商品不在评测商品表中：{task['product']}")
    if task["platform"] not in ("小红书", "抖音图文"):
        raise ValueError(f"{task['id']} 的平台不在支持范围：{task['platform']}")
    if task["copy_style_default"] not in ("A", "B"):
        raise ValueError(f"{task['id']} 的 copy_style_default 必须是 A/B")
    if task["poster_template_default"] not in ("A", "B", "C"):
        raise ValueError(f"{task['id']} 的 poster_template_default 必须是 A/B/C")


def make_run_dir(root: Path, mode: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = root / f"{stamp}-{mode}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def image_bytes(image: dict, *, timeout: float = 60.0) -> tuple[bytes | None, str, str | None]:
    """Return (bytes, mime, error) from a provider image payload."""
    if not image:
        return None, "", "没有图片结果"
    if image.get("error"):
        return None, "", str(image["error"])
    if image.get("base64"):
        fmt = (image.get("format") or "png").lower()
        mime = {
            "svg+xml": "image/svg+xml",
            "svg": "image/svg+xml",
            "png": "image/png",
            "jpeg": "image/jpeg",
            "jpg": "image/jpeg",
        }.get(fmt, "application/octet-stream")
        try:
            return base64.b64decode(image["base64"]), mime, None
        except Exception as exc:  # noqa: BLE001 - report provider payload failure
            return None, "", f"Base64 解码失败：{exc}"
    if image.get("url"):
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                response = client.get(image["url"])
                response.raise_for_status()
                mime = response.headers.get("content-type", "").split(";")[0].strip()
                if not mime:
                    mime = mimetypes.guess_type(image["url"])[0] or "application/octet-stream"
                return response.content, mime, None
        except Exception as exc:  # noqa: BLE001 - report download failure
            return None, "", f"图片下载失败：{exc}"
    return None, "", "图片结果没有 url/base64"


def save_image(image: dict, directory: Path, stem: str) -> dict:
    raw, mime, error = image_bytes(image)
    result = {
        "format": image.get("format", ""),
        "url": image.get("url", ""),
        "mock": bool(image.get("mock")),
        "error": image.get("error", ""),
        "mime": mime,
        "bytes": len(raw or b""),
        "path": "",
    }
    if error and not raw:
        result["error"] = error
        return result
    ext = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/svg+xml": ".svg",
    }.get(mime, ".bin")
    path = directory / f"{stem}{ext}"
    path.write_bytes(raw or b"")
    result["path"] = str(path)
    return result


def clean_task_points(product: str, points: str) -> str:
    """The provider adds the product name separately; avoid duplicating it in points."""
    points = (points or "").strip()
    if points.startswith(product):
        points = points[len(product):].lstrip("，,、；; ：:")
    return points


def data_url_for_image(path: str | Path, mime: str | None = None) -> str:
    p = Path(path)
    raw = p.read_bytes()
    if not mime:
        mime = mimetypes.guess_type(str(p))[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"
