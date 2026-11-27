# Aftercare Lab · 售后协作台

一个可运行的电商售后 Agent 应用：**理解诉求 → 读取订单 → 核查规则 → 等待确认 → 原子提交 → 回读核验**。基于 FastAPI、LangGraph 和 SQLite，提供中文工作台、单 Agent 与多 Agent 两种处理方式、检查点恢复、隔离评测及 Docker 部署。

项目面向个人实践和面试演示。订单、店铺规则、支付与物流为本地仿真；接入真实模型后仍不会发生真实退款或发货，转人工也尚未连接坐席系统。

首次使用请阅读 [用户手册](docs/user-manual.md)。协作细节见 [多 Agent 说明](docs/multi-agent-guide.md)，当前检查结果见 [验收记录](docs/verification.md)。

## 启动

启动 Docker Desktop，在 PowerShell 中运行：

```powershell
Set-Location D:\harness_demo
docker compose up -d --build
```

如果找不到 `docker`：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start.ps1
```

打开 [工作台](http://localhost:8765)，接口说明为 [API 文档](http://localhost:8765/docs)。服务仅绑定本机 `127.0.0.1:8765`，数据保存在命名卷 `aftercare-lab_aftercare-data`。普通重启和重新创建容器保留订单、任务及回执。当前采用单个应用 worker。

## 处理方式

| 方式 | 行为 | 默认每任务调用上限 |
| --- | --- | --- |
| 多 Agent 协作（默认） | 协调 Agent 提案，政策及订单 Agent 分别核查，协调汇总后进入程序核验与用户确认 | 全团队共享 12 次 |
| 单 Agent | 协调 Agent 理解诉求、读取工具并提交计划，程序核验后等待用户确认 | 6 次 |

三个协作角色使用同一配置模型、独立上下文和受限只读工具，按顺序运行。团队分歧会暂停执行，模型不能覆盖后台规则。

运行模式与处理方式独立：`AGENT_MODE=demo` 使用有限规则模拟，免费且模型调用为 0；`AGENT_MODE=llm` 才使用真实模型。免费模拟不代表真实模型理解能力。

## 操作示例

1. 查询 O1002：发送“查询订单 O1002 的状态。”，不需要执行确认。
2. 部分退货：点击“部分退货”，发送请求，检查商品、数量、金额与依据后确认或撤回。
3. 查看右侧角色结论和执行时间线，确认后到“售后记录”核对回执。
4. 演示恢复：新申请发送前勾选“提交后模拟一次响应超时”，确认后点击“从检查点恢复”，核对复用原回执且没有重复处理。
5. 在“评测实验”运行免费离线回归，使用隔离订单验证 24 个多 Agent 业务与恢复场景。

示例要求商品仍有可处理数量且在政策期限内。签收时间随首次初始化生成，此后自然增加；此前的提交也会减少可处理数量。重复实验请使用隔离评测，不要重置已有业务数据。

## 配置真实模型

仅当 `.env` 不存在时才复制 `.env.example`；已有配置直接编辑，避免覆盖。

```dotenv
AGENT_MODE=llm
LLM_BASE_URL=https://your-provider.example/v1
LLM_MODEL=your-tool-calling-model
LLM_API_KEY=your-key
LLM_MAX_CALLS=6
LLM_TEAM_MAX_CALLS=12
LLM_TIMEOUT_SECONDS=45
LLM_THINKING=disabled
LLM_MAX_OUTPUT_TOKENS=2048
```

修改后运行 `docker compose up -d --build --force-recreate`。API 根地址通常包含 `/v1`，不应包含 `/chat/completions`。模型必须支持标准 `tools` / `tool_calls`。缺少配置、接口不支持或网络失败会明确报错，不会自动切回规则模拟。

调用上限跨澄清、恢复和角色累计，失败请求也占用预算。页面只显示服务商返回的 Tokens，不估算费用。`LLM_THINKING` 专用参数仅发送给 DeepSeek 官方接口；其他服务商仍需联调。

## 评测与检查

“评测实验”包含两个独立入口：

- **免费离线回归**：24 个隔离场景，默认验证多 Agent 流程；不调用模型、不修改工作台订单。
- **真实模型评测**：按所选处理方式运行所选案例，检查计划、工具、确认、业务回执和恢复；默认多 Agent、基础 6 项、整批上限 64 次。会产生服务商费用，支持停止后续调用和下载报告。

真实评测只有计划与金额符合预期才在测试数据库自动确认。工作台的写入操作仍要求用户确认。具体判定和预算说明见 [评测说明](docs/evaluation.md)。

本地开发需 Python 3.12：

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m app.evaluation --output artifacts/offline-evaluation.json
```

可选浏览器检查需要本机 Edge：

```powershell
npm install --prefix .tools --ignore-scripts --no-audit --no-fund playwright
node scripts/browser-check.cjs
node scripts/browser-model-check.cjs
node scripts/browser-docker-check.cjs
```

前两个脚本使用临时服务及测试数据；模型页面检查使用合成响应，不调用服务商。第三个检查本机 Docker 应用，只启动免费隔离回归，核对现有订单、回执和任务未变。输出位于 `artifacts/`。

真实模型命令行评测需已配置的 Python 环境和 `.env`，会调用服务商：

```powershell
python -X utf8 -m app.model_evaluation --strategy multi --max-calls 64 --output artifacts/model-evaluation.json
```

## 业务边界

支持部分退货、同款换货、待发货整单取消、订单查询、澄清和转人工状态。每次退换处理一种商品。数量、客户范围、签收窗口、例外商品及订单版本由程序核验，金额使用整数分计算。

确认绑定当前方案，提交前重新核验版本和业务规则。订单变更与业务回执在同一 SQLite 事务提交，同一任务按 `run_id` 去重；提交后超时可恢复原任务。

演示请求头 `X-Customer-ID` 不是生产认证。当前没有真实支付、物流、仓库、人工队列或多副本调度。规则检索为关键词排序；评测是自建场景，不是官方基准成绩。

## 代码导航与复用

| 路径 | 内容 |
| --- | --- |
| `app/main.py`、`app/static/` | API 与中文工作台 |
| `app/workflow.py` | 图编排、确认中断、检查点恢复 |
| `app/agents.py`、`app/team.py` | 工具循环、独立核查和团队门控 |
| `app/domain.py`、`app/store.py` | 业务规则、事务与持久化 |
| `app/model_evaluation.py`、`app/model_cases.py` | 真实模型隔离评测 |
| `app/evaluation.py` | 免费规则与恢复回归 |
| `tests/`、`scripts/` | 自动测试、启动与浏览器检查 |
| `docs/` | 用户手册、架构、协作、评测和验收说明 |

编排与持久化复用 [LangGraph](https://github.com/langchain-ai/langgraph) 及其 SQLite checkpointer，接口复用 [FastAPI](https://github.com/fastapi/fastapi)。本项目实现售后业务、工具权限、确认、事务去重、恢复、工作台和评测。详见 [架构说明](docs/architecture.md)。
