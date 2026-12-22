# Aftercare Lab · 电商智能售后协作台

面向中国大陆电商场景的可运行 Agent 项目：**客户申请 → 模型理解 → 政策与订单独立核查 → 客户确认 → 客服复核 → 外部退货申请 → 回读与审计**。

核心使用 LangGraph、FastAPI 和 SQLite，接入官方 Medusa 2.18.0 电商后端与独立 PostgreSQL。包含登录与角色权限、客服工单、附件、后台任务及 SSE 进度、公开政策来源库、公开测试资产和真实模型评测。当前外部接入支持创建 Medusa 原生退货申请单（RMA），不代表退款到账、仓库验货或真实商家生产上线。

- [完整用户手册](docs/user-manual.md)
- [本轮修改审计与部署状态](docs/reliability-and-routing-audit.md) · [四策略实测结果](docs/risk-routing-results-20261216.md) · [新版独立演示](docs/risk-routing-demo.md)
- [原申请修订与优惠结算演示](docs/revisions-and-settlement.md)
- [客户与客服操作说明](docs/service-console.md)
- [独立电商后端接入](docs/commerce-integration.md)
- [公开数据与政策依据](docs/public-data-and-policy.md)
- [真实历史交易导入与演练](docs/order-datasets.md)
- [面试演示指南](docs/interview-demo.md)
- [架构](docs/architecture.md) · [多 Agent 协作](docs/multi-agent-guide.md) · [评测说明](docs/evaluation.md) · [验收记录](docs/verification.md)

## 本机启动

默认部署需要 Docker Desktop 和 Python 3.12（用于初始化随机沙箱凭据），不需要在主机安装 Node.js。保留已有 `.env` 模型配置，不要用示例文件覆盖。先启动 Docker Desktop，在 PowerShell 运行：

```powershell
Set-Location D:\harness_demo
powershell -ExecutionPolicy Bypass -File scripts/start-commerce.ps1
powershell -ExecutionPolicy Bypass -File scripts/start.ps1
powershell -ExecutionPolicy Bypass -File scripts/accounts.ps1
```

前两步分别启动电商沙箱容器与主应用容器，最后一步仅在本机读取初始化生成的随机账户，切勿将密码提交、截图或发布。`.env.commerce` 保存独立沙箱凭据，启动脚本自动读取它与原有 `.env`，不需要将密钥复制到网页。

在同一浏览器分别打开三个标签页：[客户](http://localhost:8765/operations?workspace=customer)、[客服](http://localhost:8765/operations?workspace=support)、[管理员](http://localhost:8765/operations?workspace=admin)，使用相应账户登录。三个角色独立保持登录，刷新或退出其中一个角色不会覆盖其他角色。页面侧栏也提供角色入口。

当前已实际验证 **Docker 主应用 + Docker Medusa + Docker PostgreSQL** 全容器部署，服务健康检查已通过。`start-commerce.ps1` 默认使用这一方式；本机 Node 开发回退需显式传入 `-Native`，此时才需要 Node.js 20 或以上。若当前构建 shell 的 Docker CLI 认证请求需要代理，可加 `-ProxyUrl 'http://127.0.0.1:7897'`；该参数仅设置脚本进程环境。说明与命令见 [电商接入文档](docs/commerce-integration.md)。

## 已有镜像的日常启动

在本机已经完成首次构建后，可跳过重建，避免面试前重复访问镜像仓库：

```powershell
Set-Location D:\harness_demo
powershell -ExecutionPolicy Bypass -File scripts/start-commerce.ps1 -NoBuild
powershell -ExecutionPolicy Bypass -File scripts/start.ps1 -NoBuild
powershell -ExecutionPolicy Bypass -File scripts/accounts.ps1
```

逐行执行，行末不要附加反斜杠。需要重新构建时移除 `-NoBuild`；当前机器需要构建代理时，电商脚本增加 `-ProxyUrl http://127.0.0.1:7897`。启动脚本以带BOM的UTF-8保存，兼容Windows PowerShell 5.1中文解析。

## 如何演示

1. 管理员在服务中心点击“新建演示批次”，记录返回的客户 C001 测试订单编号。每次点击追加独立新订单，不重置旧订单与已处理数量。
2. 客户刷新，选择新生成的普通商品订单，发送“数据线买多了，只退一条，键盘和另一条线保留”。快捷示例会选择符合期限及剩余数量条件的订单；没有可用订单时先新建批次。
3. 观察 SSE 时间线和三个角色结论。核对商品、数量、金额、政策后，点击“确认并提交客服复核”。此时尚未执行业务变更。
4. 切到客服标签页，刷新复核队列、打开工单、接单，检查依据与材料，再点击“批准当前方案”。需要调整时在独立的修订诉求框填写完整需求，保留原申请编号、更新方案版本后，客户在原申请重新确认。
5. 客户刷新查看结果，核对本地回执与 Medusa 外部 RMA 单号。重复执行同一任务时复用相同外部业务键，不能重复建立退货申请。
6. 管理员展示政策来源、公开测试集范围、运行概览和已有真实模型报告。重新运行模型评测会产生服务商费用。

## 处理方式与授权

| 处理方式 | 参与角色 | 默认每任务模型调用上限 |
| --- | --- | --- |
| 多 Agent 协作（默认） | 协调提案、政策核查、订单核查、协调汇总 | 全团队共享 18 次 |
| 单 Agent | 协调 Agent 理解诉求、读取工具并提出计划 | 6 次 |
| 一次自检（self_check） | 协调提案后额外一轮只读结构化核对 | 共享团队上限 18 次 |
| 风险路由（adaptive） | 按运行时信息选择单 Agent、自检、专家或先澄清/转人工 | 共享团队上限 18 次 |

三个角色使用同一配置模型，拥有独立上下文和只读工具权限，当前顺序运行。程序核验身份、数量、金额、政策和订单版本；模型不能授予写入权限。缺少诉求信息先澄清，实质分歧进入人工队列。质量问题可提出待复核方案，照片、检测和验货仍由客服核实。

客户确认与客服审批分别记录。修订方案不能复用客户之前的确认。初始随机账户包含 customer、customer2、support、admin；客户身份绑定到服务端会话，不接受请求头更换客户。管理员独占付费评测与管理入口。

## 政策与外部数据

管理员提供“新建演示批次”和“导入公开订单数据”两个入口。公开订单来自CC BY 4.0许可的UCI Online Retail真实英国历史交易样本；原始历史可查询，另建并明确标注条件的演练副本可进入售后流程。原商品、数量、GBP价格和来源保留，不换汇、不杜撰真实售后审批标签。详见[公开订单操作说明](docs/order-datasets.md)。

政策检索共有 35 个执行引用及来源摘要，其中 27 项公开条文摘要来自市场监管总局、国务院公开资料，带来源、条款、日期及版本。P01–P08 中包含明确标注的应用约束，不能当成法条。质量问题需要客服核验，不设置统一 30 天截止；拆封不自动等于不能退货；七日无理由退货不自动授予无理由换货。复杂促销、赠品与运费需要另行核实。

公开测试资产为 MIT 许可的 τ²-bench retail：已固定提交、许可和文件摘要，下载原始 114 个任务与数据库。当前评测适配 3 个原始保留任务的只读计划抽取，提供已知订单上下文并归一化状态、数量；不等于运行全部 114 项，也不是官方 τ² 成绩。英文基准政策与中国大陆执行政策分别维护。[数据说明](datasets/tau2-retail/README.md)

## 运行记录

客户在最近任务和售后记录中查看方案与回执；客服在复核队列和运行概览中查看材料、处理过程与审计。管理员可查看应用数据目录中保存的评测报告。运行检查见[服务检查说明](docs/verification.md)。

## 模型配置与评测

`.env` 支持 `AGENT_MODE=demo`（免费有限规则模拟）或 `llm`（真实工具调用）。真实模式需配置 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`，根地址省略 `/chat/completions`。默认 `LLM_MAX_CALLS=6`、`LLM_TEAM_MAX_CALLS=18`、请求超时 45 秒、输出上限 2048 Tokens。团队预算可通过环境变量设为 3–32 次。失败请求、跨轮澄清及恢复计入当前方案版本。客服修订后，新版本有独立的调用预算。

管理员可从页面运行免费回归、所选案例的真实模型评测，以及公开任务适配评测。真实模型评测默认多 Agent、整批上限 64 次；公开任务评测有独立小额调用上限。服务商失败或额度不足表示语义尚未评估，不应显示为理解准确率 0%。

API 文档为[本机接口文档](http://localhost:8765/docs)，详细角色及使用约束见手册。

## 工程与范围

LangGraph 负责图编排、中断和检查点；本项目实现业务规则、角色工具权限、团队门控、会话与工单、客户确认、业务事务、外部 outbox、幂等键、SSE、页面和评测。主应用采用 SQLite 和单实例任务队列；电商后端采用独立 PostgreSQL，不能据此宣称主应用已实现分布式调度。

外部执行目前仅支持退货 RMA。换货和取消仍可理解、核查或人工接管，但不伪造不支持动作的外部执行成功。附件供人工核验，不会自动证明质量问题。项目尚未接入真实资金、仓库和物流履约。

复用组件：[LangGraph](https://github.com/langchain-ai/langgraph)、[FastAPI](https://github.com/fastapi/fastapi)、[Medusa](https://github.com/medusajs/medusa-starter-default)、[τ²-bench](https://github.com/sierra-research/tau2-bench)。上游许可与固定版本见相应数据及集成目录。

## 本轮可靠性与策略更新

Medusa 业务回查改为索引精确查询，展示列表不参与存在性或容量判定；同一业务键绑定不可变请求摘要，原生唯一约束、跨进程订单锁和操作记录共同覆盖重复成单及提交后响应丢失窗口。结果未知保留原键和 uncertain，不伪称完成。

新增 self_check、adaptive，页面展示请求策略、实际路径、路由原因及版本。默认保持 multi。正式 576 条模型轨迹未证明专家策略优于一次自检；详细分母、异常和成本见本轮报告。原 8765 部署尚未替换：原库重复来源预检要求先处理历史测试数据；独立免费演示台已运行在 http://localhost:18765，使用独立账号和订单。
