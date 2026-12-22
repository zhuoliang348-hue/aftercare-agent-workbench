# 运行检查说明

项目测试脚本、截图和一次性验收报告不参与应用运行。管理员页面自带的评测功能、数据源与应用数据目录中的记录完整保留。

## 服务状态

启动Docker Desktop后，按用户手册启动电商后端和主应用：

- 主应用健康检查：`http://localhost:8765/api/health`。
- Medusa健康检查：`http://localhost:9000/health`。
- 接口文档：`http://localhost:8765/docs`。

在同一浏览器分别登录客户、客服和管理员工作区，核对订单、来源标记、任务状态和复核队列。公开数据导入入口及原始来源说明由管理员查看，客户仅查看映射到本账号的订单。

## 业务与评测记录

客户确认前及客服批准前不应生成新的业务回执。批准后核对本地回执、数量、金额、币种和Medusa退货申请编号。恢复原任务时不应重复办理。

免费回归、真实模型评测、公开任务适配评测均可在管理员页面使用。结果保存在应用数据目录；真实模型评测会产生服务商费用，不要把未评估视为准确率零，也不要从少量样本推断生产效果。

本地回执和外部RMA不代表真实资金退款或仓库验收。原始数据、模型配置、账户、订单、任务、附件、审计、检查点及Docker数据卷均需要保留。

[用户手册](user-manual.md) · [公开订单导入](order-datasets.md) · [面试演示](interview-demo.md)

## 2026-12-16 本轮实测

| 检查 | 结果 | 使用服务 |
| --- | --- | --- |
| 四策略免费基础回归 | 每组 24/24，共 96 项 | demo + 临时 SQLite，0 次模型调用 |
| 策略专项回归 | A/B/C、澄清/人工、D→C 专家门控、预算、错误报告、重启和旧版本授权通过 | 假模型/MockTransport |
| 审批 API 回归 | v1、v2 改商品数量后批准/拒绝、旧确认与旧凭据、预校验写入时序、重复审批、历史不一致恢复、丢响应通过 | 默认 MockTransport；multi/self_check/adaptive 另完成真实隔离 Medusa 联调，0 次模型调用 |
| 浏览器回归 | 默认 multi、四选项、普通 D→B、改口 D→C、路由原因、角色会话共存通过，无页面 JS 错误 | 临时 demo 服务 + Playwright/Edge，未保存截图 |
| 原分页缺陷复现 | 新准备 1003 组原生订单/退货，旧容器仍只看 1000，漏掉两个目标；新精确查询都找回 | 真实 Medusa2.18 + PostgreSQL |
| 可靠性九项 | 全部通过，详情见下表 | 两个真实 Medusa 进程，共用隔离 PostgreSQL |
| 独立部署全链路 | 18765 adaptive→self_check→客户确认→客服批准→本地回执→原生 RMA 通过 | Docker demo 应用 + 真实隔离 Medusa/PostgreSQL |
| 四策略模型实验 | 完成 288 端到端 + 288 固定候选轨迹，含全部负结果 | 真实 deepseek-flash，隔离临时业务库，禁用外部桥接 |
| 静态检查 | Ruff、JS 语法、桥接 TypeScript 检查及 PowerShell 解析通过 | 本地检查，0 次模型调用 |

可靠性九项包括：旧元数据/1000 条之外精确回查；20 请求跨两进程仅一原生单；同键商品/数量/赠品/结算冲突 409；不同键争最后一件；998 笔历史部分退货完整容量；已取消单不占用且原键不变；历史已办理量/现金分摊/赠品；未知操作不能因没查到实体就重提；原生提交后操作登记失败、服务重启、客户端重建、回查短时离线再找回原 ID。离线回查故障用 MockTransport 503，其余成单、约束和重启为真实沙箱。

[最终九项报告](../data/reports/accept_1797389566846338500.json) · [命令与完整日志](../data/reports/bridge-reproducibility-20261216.json) · [旧/新分页回查复现](../data/reports/pagination-old-new-repro-20261216.json) · [独立部署回执](../data/reports/deployed-isolated-demo-20261216.json)。之前失败的夹具准备/代理 502 报告均保留，没有替换成通过记录；免费评测撤回参数问题的 23/24 报告和修正后的 24/24 报告也分别保留。

新机器准备大于 1000 条夹具（仅 verification 容器，可能需数分钟，0 次模型调用）：

```powershell
$env:NO_PROXY='localhost,127.0.0.1,host.docker.internal'
docker compose -f compose.verification.yaml up -d --build medusa medusa-secondary
python -B scripts/seed_bridge_verification.py
python -B scripts/verify_bridge.py
```

seed 脚本默认拒绝覆盖既有红测证据；本机原红测保留，新重建夹具写到 .cache/verification/pagination-replay-v1.json。要使用新夹具回归，设置 $env:VERIFICATION_PAGINATION_FIXTURE='.cache/verification/pagination-replay-v1.json'。缺少夹具时脚本明确失败，不跳过该项。

原业务库预检发现两笔重复的 SANDBOX-SMOKE-ORDER，迁移因此停止，未删除实体；另有一个历史已批准未完成工单只读保留。原部署未替换。具体实体、备份、处理建议和回退见 [审计](reliability-and-routing-audit.md) 与 [升级说明](reliability-upgrade.md)。
