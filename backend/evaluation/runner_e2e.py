"""Product end-to-end runner against the local FastAPI agent API.

The 20-task set is single-turn, but the current product asks for style/template/points
on the first response. This runner keeps the original prompt untouched and supplies a
fixed clarification protocol from the JSONL fields; every extra user turn is recorded.
"""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

from .config import (
    BACKEND_DIR,
    COPY_STYLE_LABEL,
    DEFAULT_MAX_TURNS,
    DEFAULT_TIMEOUT,
    EVAL_BRAND_ID,
    EVAL_DIR,
    EVAL_PRODUCT_IDS,
    RUNTIME_DIR,
)
from .dataio import clean_task_points, save_image, write_json

TERMINAL = {"succeeded", "failed", "cancelled"}


class E2EClient:
    def __init__(self, base_url: str, access_key: str = "", timeout: float = DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        headers = {"X-Access-Key": access_key} if access_key else {}
        self.client = httpx.Client(base_url=self.base_url, timeout=timeout, headers=headers)

    def close(self) -> None:
        self.client.close()

    def _json(self, response: httpx.Response) -> dict:
        response.raise_for_status()
        return response.json()

    def create_task(self, brand_id: str | None = None, sku_id: str | None = None) -> dict:
        return self._json(self.client.post(
            "/api/agent/conversations",
            json={"brand_id": brand_id, "sku_id": sku_id, "demo": False},
        ))

    def get_task(self, task_id: str) -> dict:
        return self._json(self.client.get(f"/api/agent/conversations/{task_id}"))

    def send(self, task_id: str, text: str, revision: int, copy_style: str = "natural") -> str:
        response = self.client.post(
            f"/api/agent/conversations/{task_id}/messages",
            json={
                "request_id": uuid.uuid4().hex,
                "text": text,
                "expected_revision": revision,
                "copy_style": copy_style,
            },
        )
        if response.status_code == 409:
            raise RuntimeError(f"任务版本冲突：{response.text[:300]}")
        return self._json(response)["run_id"]

    def wait_run(self, run_id: str, timeout: float = DEFAULT_TIMEOUT) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            run = self._json(self.client.get(f"/api/agent/runs/{run_id}"))
            if run.get("status") in TERMINAL:
                return run
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {run_id} 超时")
            time.sleep(0.6)


def find_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_health(base_url: str, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            response = httpx.get(base_url.rstrip("/") + "/api/health", timeout=2)
            if response.status_code == 200:
                return
        except Exception as exc:  # noqa: BLE001 - keep waiting for server startup
            last = exc
        time.sleep(0.5)
    raise RuntimeError(f"服务未在 {timeout}s 内启动：{last}")


def ensure_runtime(runtime: Path, *, reset: bool = False) -> None:
    if reset and runtime.exists():
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, str(EVAL_DIR / "seed_runtime.py"), str(runtime)],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise RuntimeError(f"评测 RAG 运行时初始化失败：{result.stderr or result.stdout}")


def start_server(runtime: Path, port: int, log_path: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env.update({
        "APP_DATA_DIR": str(runtime),
        "BRAND_DATABASE_URL": "sqlite:///" + (runtime / "brand-knowledge.db").as_posix(),
        "BRAND_STORAGE_DIR": str(runtime / "brand-files"),
        "WORKSPACE_LOCAL_ONLY": "true",
        "SEED_DEMO_DATA": "false",
        "PYTHONIOENCODING": "utf-8",
    })
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    process._evaluation_log = log  # type: ignore[attr-defined]
    return process


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
    log = getattr(process, "_evaluation_log", None)
    if log:
        log.close()


def select_copy(body: str, platform: str) -> str:
    body = (body or "").strip()
    if not body:
        return ""
    sections = re.findall(r"【([^】]+)】\s*(.*?)(?=\n*【[^】]+】|\Z)", body, re.S)
    if not sections:
        return body
    wanted = "小红书" if platform in ("小红书", "xiaohongshu") else "抖音"
    for name, text in sections:
        if name.strip() == wanted:
            return text.strip()
    for name, text in sections:
        if wanted in name:
            return text.strip()
    return sections[0][1].strip()


def assets(api_task: dict, platform: str, out_dir: Path) -> tuple[str, dict, dict]:
    state = api_task.get("state") or {}
    artifacts = state.get("artifacts") or []
    copies = [item for item in artifacts if item.get("kind") == "content"]
    posters = [item for item in artifacts if item.get("kind") == "poster"]
    copy_artifact = max(copies, key=lambda item: item.get("version", 0), default=None)
    poster_artifact = max(posters, key=lambda item: item.get("version", 0), default=None)
    copy_text = select_copy((copy_artifact or {}).get("body", ""), platform)
    if copy_artifact and copy_artifact.get("mock"):
        copy_text = ""
    poster = save_image((poster_artifact or {}).get("image") or {}, out_dir, "poster")
    return copy_text, poster, {"copy": copy_artifact or {}, "poster": poster_artifact or {}}


def _last_assistant(task: dict) -> str:
    state = task.get("state") or {}
    for message in reversed(state.get("messages") or []):
        if message.get("role") == "assistant" and (message.get("content") or "").strip():
            return message["content"]
    return ""


def _pending(task: dict, key: str) -> dict:
    return (task.get("state") or {}).get(key) or {}


def run_task(client: E2EClient, task: dict, out_dir: Path, *, max_turns: int = DEFAULT_MAX_TURNS) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    copy_points = clean_task_points(task["product"], task["copy_selling_points"])
    poster_points = clean_task_points(task["product"], task["poster_selling_points"])
    started = time.perf_counter()
    first_latency = None
    turns = 0
    task_id = client.create_task(
        EVAL_BRAND_ID,
        EVAL_PRODUCT_IDS[task["product_index"]],
    )["id"]

    def send_and_wait(text: str, copy_style: str = "natural") -> dict:
        nonlocal turns
        current = client.get_task(task_id)
        run_id = client.send(task_id, text, current["revision"], copy_style)
        run = client.wait_run(run_id)
        turns += 1
        if run.get("status") != "succeeded":
            raise RuntimeError(f"run 未成功：{run.get('status')} {run.get('error') or ''}")
        return client.get_task(task_id)

    current = send_and_wait(task["prompt"], "natural")
    first_latency = round(time.perf_counter() - started, 3)
    first_copy, first_poster, _ = assets(current, task["platform"], out_dir)

    for _ in range(max_turns):
        copy_text, poster, _ = assets(current, task["platform"], out_dir)
        copy_ok = bool(copy_text.strip())
        poster_ok = bool(poster.get("path")) and not poster.get("mock") and not poster.get("error")
        if copy_ok and poster_ok:
            break
        last = _last_assistant(current)
        pending_poster = _pending(current, "pending_poster")
        pending_copy = _pending(current, "pending_copy")

        if not poster_ok:
            if pending_poster:
                if pending_poster.get("awaiting") == "choices":
                    current = send_and_wait(f"模板{task['poster_template_default']}，产品是{task['product']}")
                elif pending_poster.get("awaiting") == "points":
                    current = send_and_wait(f"卖点：{poster_points}")
                elif pending_poster.get("awaiting") == "product":
                    current = send_and_wait(task["product"])
                else:
                    current = send_and_wait(f"帮我做{task['product']}的海报")
                continue
            current = send_and_wait(f"帮我做{task['product']}的海报，模板{task['poster_template_default']}")
            continue

        if not copy_ok:
            if pending_copy:
                if "风格" in last:
                    current = send_and_wait(f"{task['copy_style_default']}. {COPY_STYLE_LABEL[task['copy_style_default']]}")
                elif "卖点" in last:
                    current = send_and_wait(f"卖点：{copy_points}")
                else:
                    current = send_and_wait(f"卖点：{copy_points}")
                continue
            # Include the JSONL copy points in the very first copy request so the
            # fixed selling-point field is actually consumed (not the request text).
            current = send_and_wait(f"卖点：{copy_points}，文案", "natural")
            continue
        break

    final_copy, final_poster, raw_assets = assets(current, task["platform"], out_dir)
    elapsed = round(time.perf_counter() - started, 3)
    write_json(out_dir / "conversation.json", {
        "task_id": task_id,
        "messages": (current.get("state") or {}).get("messages") or [],
        "artifacts": [
            {key: value for key, value in item.items() if key != "image"}
            for item in (current.get("state") or {}).get("artifacts") or []
        ],
        "first_round_status": _status(first_copy, first_poster),
    })
    return {
        "id": task["id"],
        "mode": "e2e",
        "product": task["product"],
        "platform": task["platform"],
        "copy_text": final_copy,
        "copy_mock": False,
        "copy_error": "",
        "poster": final_poster,
        "poster_error": final_poster.get("error", ""),
        "latency_sec": elapsed,
        "first_round_latency_sec": first_latency,
        "first_round_status": _status(first_copy, first_poster),
        "turns": turns,
        "copy_selling_points": task["copy_selling_points"],
        "poster_selling_points": task["poster_selling_points"],
        "copy_style_default": task["copy_style_default"],
        "poster_template_default": task["poster_template_default"],
        "raw_assets": raw_assets,
    }


def _status(copy_text: str, poster: dict) -> str:
    from .rules import first_round_status
    return first_round_status(copy_text, poster)


def run_all(
    tasks: list[dict],
    run_dir: Path,
    *,
    base_url: str | None = None,
    start: bool = False,
    port: int = 0,
    runtime: Path = RUNTIME_DIR,
    reset_runtime: bool = False,
) -> dict[str, dict]:
    access_key = os.getenv("APP_ACCESS_KEY", "")
    process = None
    if start:
        ensure_runtime(runtime, reset=reset_runtime)
        port = port or find_port()
        base_url = f"http://127.0.0.1:{port}"
        process = start_server(runtime, port, run_dir / "server.log")
        try:
            wait_health(base_url)
        except Exception:
            stop_server(process)
            raise
    elif not base_url:
        base_url = "http://127.0.0.1:8021"

    client = E2EClient(base_url, access_key)
    results: dict[str, dict] = {}
    try:
        for index, task in enumerate(tasks, 1):
            print(f"[e2e {index}/{len(tasks)}] {task['id']} {task['product']} {task['platform']}", flush=True)
            try:
                results[task["id"]] = run_task(client, task, run_dir / task["id"])
            except Exception as exc:  # noqa: BLE001 - keep the batch running
                print(f"[e2e {task['id']}] failed: {type(exc).__name__}: {exc}", flush=True)
                results[task["id"]] = {
                    "id": task["id"],
                    "mode": "e2e",
                    "product": task["product"],
                    "platform": task["platform"],
                    "copy_text": "",
                    "copy_mock": False,
                    "copy_error": f"{type(exc).__name__}: {exc}",
                    "poster": {},
                    "poster_error": f"{type(exc).__name__}: {exc}",
                    "latency_sec": 0.0,
                    "first_round_latency_sec": 0.0,
                    "first_round_status": "均未生成",
                    "turns": 0,
                    "copy_selling_points": task["copy_selling_points"],
                    "poster_selling_points": task["poster_selling_points"],
                    "copy_style_default": task["copy_style_default"],
                    "poster_template_default": task["poster_template_default"],
                }
    finally:
        client.close()
        if process:
            stop_server(process)
    return results
