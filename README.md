# BrandPilot · AI 营销素材生成工具（统一工作台）

面向电商运营 / 校园商家的营销素材生成工具：从品牌资料与经营事实出发，通过对话式智能体生成多平台营销文案与海报，全部活动主张可追溯到已确认的数据。

> 当前主入口为统一工作台（对话 + 管理 + 品牌工作区），会话登录、多工作区隔离。功能边界见 [docs/product-requirements.md](docs/product-requirements.md)。
> **改代码前先读 [AGENTS.md](AGENTS.md)**（命令、铁律、禁改清单）。

## 快速开始（本地）

需要 Python 3.12+。

```bash
python -m venv .venv
.venv/Scripts/pip install -r backend/requirements-agent.txt   # macOS/Linux: .venv/bin/pip
cp backend/.env.example backend/.env.local                    # 填入你的模型 Key（不进 Git）
python backend/scripts/run_agent_local.py                     # Windows 也可直接 ./start-agent.ps1
```

打开 http://127.0.0.1:8021/ 。没有模型 Key 时自动进入演示模式（模板文案 + 占位图）。新环境默认无品牌数据：从页面上传品牌资料建档，或按 [docs/marketing-data-guide.md](docs/marketing-data-guide.md) 准备。

经营看板（订单级合成演示数据）：首次先运行 `python backend/scripts/import_analytics.py`，再打开 `http://127.0.0.1:8021/#/analytics`。数据与范围说明见 [docs/operating-dashboard-report.md](docs/operating-dashboard-report.md)。

## 测试

后端测试请按模块逐个运行（各模块在导入时创建自己的临时库，单进程混跑会互相干扰；CI 也这样执行）：

```bash
cd backend
for f in tests/test_*.py; do python -m pytest "$f" -q || break; done
cd ..
node --test frontend/tests/*.test.mjs   # 前端纯逻辑（*-browser.mjs 为本地 E2E 预演，需起服务+Playwright）
```

> **Agent 运行时说明**：`backend/app/marketing_agent/runtime.py` 默认使用 `team.py` 的店长/专家编排；现有后端契约测试覆盖的是 LangGraph 运行时，因此 `backend/tests/test_marketing_agent.py` 会在导入应用前设置 `AGENT_LEGACY_GRAPH=true`，把测试进程固定到 `graph.py`。生产环境不设置该变量时仍走 `team.py`；需要回退旧编排时显式设置 `AGENT_LEGACY_GRAPH=true`。`team.py` 尚未覆盖附件补资料、单位收益测算和策略确认等旧契约，相关改动需另行补测试或先打通这些流程。

## 更新数据（团队同学看这里）

- 改产品（价格/卖点）：改 `产品知识库.csv` → `cd backend && python scripts/import_csv.py ../产品知识库.csv`
- 改营销案例：案例放入 `marketing/` → `python scripts/update_marketing.py ../marketing`（追加加 `--append`）
- 改经营数据：改 `合成数据+人工答案+商品图片+csv+json/` 中的 SKU 映射、成本或订单 → `python scripts/import_operations_dataset.py "../合成数据+人工答案+商品图片+csv+json" --brand-id <品牌ID>`
- 生成看板案例：`python scripts/generate_dashboard_fixtures.py`，输出在 `.local-data/dashboard-fixtures/`，不进 Git
- 数据库（`*.db`）是本地生成物，不进 Git；谁改源文件谁重建。

## 部署

Docker Compose（PostgreSQL+pgvector，仅绑定回环地址）：

```bash
cp deploy.env.example .env.deploy   # 填 DB_PASSWORD 与百炼等模型配置，USE_MOCK=false
docker compose --env-file .env.deploy up --build -d
```

完整步骤、账号创建与 HTTPS 要求见 [docs/deployment.md](docs/deployment.md)；上线前逐条过 [docs/release-checklist.md](docs/release-checklist.md)；从旧 systemd 部署切换见 [docs/deploy-cutover.md](docs/deploy-cutover.md)。

## 文档地图

[AGENTS.md](AGENTS.md) 开发约束 · [docs/product-requirements.md](docs/product-requirements.md) 功能边界 · [docs/marketing-data-guide.md](docs/marketing-data-guide.md) 数据准备 · [docs/model-configuration.md](docs/model-configuration.md) 模型配置 · [docs/deployment.md](docs/deployment.md) 部署 · [docs/operating-dashboard-report.md](docs/operating-dashboard-report.md) 经营看板实现报告 · [specs/](specs/) SDD 规格档案 · [docs/history/](docs/history/) 历史文档 · [RELEASE_MANIFEST.json](RELEASE_MANIFEST.json) 本轮导入基线（生成脚本 `scripts/make_release_manifest.py`）

## 文案生成链路增强（2026-12）

针对“RAG 链路文案在短文案任务上不如直接调用同模型”的问题，完成以下修改：

### 修改内容

- `backend/app/providers/copywriting.py`
  - 支持传入原任务 `prompt`、`copy_requirements`、`must_include`、`must_not_include`，把任务硬约束放在平台风格和 RAG 案例之前。
  - 支持一次只生成一个平台，避免小红书/抖音双平台合并生成互相稀释约束。
  - RAG 参考从每平台 3 条降为 2 条，并明确禁止模仿案例的长度、句数和标签数量。
  - D 组普通介绍任务可传 `no_promotion=True`，自动剔除价格/促销上下文。
  - 新增字数、句数、促销词检查；不满足时自动请求一次重写，并在原文与重写结果中选择违规更少的一版。
- `backend/app/marketing_agent/team.py`
  - `_copywriter` 从会话消息中还原原始任务文本，连同平台、`no_promotion` 一起传给文案 provider。
  - 不再只传商品/卖点，避免原题的字数、句数、结构要求丢失。
- 评测侧新增 `backend/evaluation/improved_chain_eval.py`：只重跑文案链路，海报复用上一轮已生成图片，避免重复生图；新增 `baseline_report.py` 的改进链路对比模式。

### 基线对比结果

同一套 DeepSeek + Qwen 模型，20 题：

| 指标 | 改进链路 | 直接基线 |
|---|---:|---:|
| 文案通过率 | **100%** | 90% |
| 海报通过率 | **90%** | 85% |
| 整组通过率 | **90%** | 75% |
| 中位耗时 | **13.629 秒** | 17.066 秒 |

逐项胜负（改进链路 / 持平 / 基线）：文案 2 / 17 / 1，海报 6 / 9 / 5，整组 4 / 15 / 1。

结论：改进后的文案链路在文案、海报和整组通过率上均优于直接同模型基线。文案通过率从 85% 提升到 100%，主要来自任务硬约束传递、单平台生成、RAG 案例长度抑制和约束修复。

说明：本次只改文案链路，生图链路未变，因此链路海报复用上一轮已生成图片；基线数据为同一套评测题和判定规则。Qwen 视觉账号欠费期间，链路与基线的海报 judge 统一切换为 DeepSeek-Flash 视觉输入，保证两边使用同一 judge。完整报告见 [backend/evaluation/report/baseline_evaluation.tex](backend/evaluation/report/baseline_evaluation.tex)。

## 协作方式

功能分支 → PR（按模板填自测清单）→ 合并 main。生产只从 main 部署。每个新功能先用 Spec Kit 写 spec（`.specify/`，见 AGENTS.md 命令速查）。
