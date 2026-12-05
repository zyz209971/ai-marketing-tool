# BrandPilot 20 题图文评测

本目录只做评测，不修改业务代码。任务定义在 `data/brandpilot_eval.jsonl`，
字段说明见 `method.txt`，任务由 `data/build_jsonl.py` 生成。

## 两套评测

- `provider`：直接调用文案/生图 provider，测「生成能力」。
  - 文案：`app.providers.copywriting.generate_copy`
  - 海报：`app.providers.image` + 默认模板 A
  - 使用 JSONL 中的 `copy_selling_points` / `poster_selling_points`
- `e2e`：启动本地 FastAPI 服务，按真实 Agent API 跑「产品端到端」。
  - 原 prompt 不改；
  - 首轮追问时用 JSONL 的卖点字段补答，风格/模板默认 A；
  - 记录首轮状态、补答轮数和最终文案/海报；
  - 使用隔离运行目录，只含 5 款评测商品，避免线上 RAG 串品牌。

## 评测专用模型 API

评测的文案、Agent、视觉、生图、judge 全部走独立配置，不读业务 `.env` 的模型 Key。
**DeepSeek 和 Qwen 不是同一个 API，必须分别填写：**

```dotenv
# 文字模型：DeepSeek
EVAL_TEXT_BASE_URL=https://你的DeepSeek兼容地址/v1
EVAL_TEXT_API_KEY=sk-你的DeepSeekKey

# 生图 / 视觉 / Embedding：Qwen
EVAL_QWEN_BASE_URL=https://你的Qwen兼容地址/v1
EVAL_QWEN_API_KEY=sk-你的QwenKey
```

其他模型：

```dotenv
EVAL_COPY_MODEL=deepseek-flash
EVAL_IMAGE_MODEL=qwen-image-2.1-pro
EVAL_VISION_MODEL=qwen3-vl-plus
EVAL_EMBED_MODEL=text-embedding-v3
EVAL_EMBED_DIMENSIONS=1024
```

`eval.env` 已被 gitignore 排除。评测启动时会按用途覆盖：

- 文案 / Agent / 意图 / judge → `QWEN_BASE_URL + WORD_API_KEY + COPY_MODEL`
- 生图 → `IMAGE_BASE_URL + IMAGE_API_KEY + IMAGE_MODEL`
- 视觉 → `VISION_MODEL`（judge 使用 Qwen API）
- Embedding → `EMBED_BASE_URL + EMBED_API_KEY + EMBED_MODEL`

只有显式加 `--allow-business-env` 才会在找不到完整配置时回退业务 `.env`（仅调试用）。

注意：`EVAL_TEXT_BASE_URL` / `EVAL_QWEN_BASE_URL` 是**模型 API 地址**；e2e 的本地服务地址用 `--base-url`
或 `EVAL_E2E_BASE_URL`，三者不要混用。

## 运行

在 `backend/` 下：

```bash
# 只跑生成能力，1 题，不评分
python -m evaluation.evaluate --mode provider --limit 1 --no-judge

# 只跑产品端到端，1 题，自动启动隔离服务
python -m evaluation.evaluate --mode e2e --limit 1 --start-server

# 全量：生成能力 + 产品端到端，自动评分
python -m evaluation.evaluate --mode both --start-server
```

常用参数：

- `--ids A01,C01`：只跑指定题
- `--limit N`：只跑前 N 题
- `--no-judge`：只采集，不调用 LLM/VLM judge
- `--reset-runtime`：重建 e2e 隔离 RAG/品牌目录
- `--output`：输出根目录，默认 `evaluation/outputs`
- `--data-dir`：e2e 隔离运行目录，默认 `evaluation/.runtime/e2e`
- `--eval-env`：评测模型配置文件，默认 `evaluation/eval.env`
- `--allow-business-env`：仅调试用，找不到 `eval.env` 时回退 `backend/.env`

## 判定

- `first_round_status`：只看首轮是否产出有效文案/海报；追问不算产出。
- `copy_verdict` / `poster_verdict`：四级判定，规则见 `rules.py` 与 `judge.py`。
- `group_pass`：最终文案与海报均生成、两项均达到「可直接发/小改可发」、且图文核心事实一致。
- `latency_sec`：最终完成耗时；e2e 另存 `first_round_latency_sec`。
- `note`：结构化问题摘要；完整证据在 `evidence.jsonl`。

## 输出

每次运行创建 `outputs/<timestamp>-<mode>/`：

```text
provider/ or e2e/
  <id>/result.json       # 文案、海报、耗时、轮数
  <id>/poster.png        # 真实海报
  <id>/judge.json        # LLM/VLM 子项
  <id>/conversation.json # e2e 的消息与 artifact 摘要
  brandpilot_eval.annotated.jsonl
  evidence.jsonl
  summary.json
  report.md
```

## 注意

- `judge.py` 需要 `COPY_MODEL` / `VISION_MODEL` 对应的文字/视觉 Key；没有 Key 时用 `--no-judge`。
- 当前产品首轮会追问模板/卖点，所以 e2e 的 `first_round_status` 预计多为「均未生成」；
  这是产品编排现状，不代表最终内容质量。最终内容看补答后的文案/海报判定。
- `provider` 模式不启动服务，但使用 `evaluation/eval.env` 的评测模型配置。
- 生成图/数据库/日志都在 `.runtime` 与 `outputs`，不提交。
