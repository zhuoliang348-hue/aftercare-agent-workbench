# 幂等恢复与风险路由：采纳审计

2026-12-16，按当前工作区源码审计并实现。结论：P0-A 的可靠性问题成立，应独立交付；P0-B 作为可切换、可验证的策略实验采纳，不预设多 Agent 优于自检，不自动改变默认策略。

## 发现与采纳

| 优先级 | 发现与证据 | 处理 |
| --- | --- | --- |
| P0 | 旧桥接把 take:1000 展示页当作存在性和历史容量依据。隔离库 1003 笔订单/退货中，旧接口确实漏掉目标，红测保存在 .cache/verification/legacy-pagination-red.json。 | 精确索引查询来源订单和操作键；全部有效历史数量按订单 SQL 聚合；保留列表仅供展示。 |
| P0 | 本地唯一回执不能覆盖原生 RMA 提交成功、响应或操作登记丢失窗口。 | 原生退货 metadata 唯一索引 + 成单端持久操作表 + 同键摘要 + 操作键/订单 PostgreSQL 会话锁；真实重启和故障注入已验收。 |
| P0 | 同键不同内容或不同键争用最后一件，必须在成单端拒绝。 | 规范化动作/商品/数量/赠品/结算摘要，冲突 409；完整历史占用、已退款基线、现金上限和最后付费商品的赠品约束。 |
| P0 | 查不到展示页、回查失败或 pending 没有实体，不等于从未执行。 | uncertain 保留原键；有实体时核验后关联；无实体但有操作记录时不盲目重提。confirmed_absent 仅维护对账可设置，界面没有绕过入口。 |
| P1 | “多 Agent 会更准”缺少证据，也缺少一次自检对照。 | 新增 self_check、adaptive；默认 multi 保留。真实四组实验及负结果见结果报告。 |
| P1 | adaptive 选 multi 时，必须真正执行专家门控，恢复不能悄悄换路径。 | requested/effective strategy 分开，路由依据和版本进检查点及事件；失败恢复复用路径，客服修订重算并失效旧确认；额度跨恢复累计。 |
| P1 | 现有免费评测把客户撤回误传成客服拒绝，造成每组 23/24。 | app/evaluation.py 改为只在批准路径传 reviewed=True。保留失败报告；修正评测后四组均 24/24。 |

## 对修改意见的补充约束

不通过提高 take 上限修复；不把 SQLite 唯一键等同于跨系统原子事务；不把未知状态改为新键重试；不删除或合并历史重复实体。数量与现金不能只看第一笔退货或第一张列表页。锁只约束遵循桥接协议的写入者，若其他 Medusa 管理接口绕过桥接写入，还需要统一入口或进一步数据库约束。

B 自检和 C 专家均为只读模型调用，不能授予资金或业务执行权限。D 的关键词规则是保守的起始路由，会有过度分流和漏识别；没有读取题号、预期标签或评测风险字段。普通请求不代表绝对低风险，仍须程序核验、客户确认和客服批准。

新保留集是开发者编写的 24 个合成场景，并非真实生产工单或第三方盲测；12 个故障场景是已知开发集。四组同样调用上限不等于同样消耗。没有把既有 2026-12-11 报告改写成新结论，没有根据新保留集负结果调提示词或选择性补跑。

## 代码交付边界

P0-A：app/commerce.py、Medusa route.ts、增量 SQL/迁移器、Dockerfile/启动脚本，以及独立 compose.verification.yaml 和 scripts/verify_bridge.py。

P0-B：app/strategies.py、routing.py、self_check.py、workflow.py，以及枚举/预算/评测和页面；scripts/verify_strategies.py、verify_strategies_ui.py、run_four_strategies.py 与新冻结数据。原 single 提示词和 multi 专家逻辑保留。

两部分没有新增第三方依赖。复用项目已有 LangGraph、Pydantic、SQLite、Medusa/pg、HTTPX 和 Playwright；Medusa 依赖沿用本机已安装的固定 2.18 镜像，未通过升级上游库引入新行为。常规 Dockerfile 仍可从锁文件构建；Dockerfile.verification 只用于复用本机已有依赖快速验收。

## 原业务数据与部署状态

原库预检发现同一来源 SANDBOX-SMOKE-ORDER 对应两笔 sandbox=true 的测试订单：

- order_01M8S0GEA4G88GWR1F7K2PBXAP，2026-12-01 14:35:29 UTC。
- order_01M8S0GFMTE8QHP6EWXKEHMY8P，2026-12-01 14:35:30 UTC。

两笔均无关联退货。新增唯一索引会按设计拒绝迁移；没有强行删除、合并、取消或改写它们。建议保留第一笔来源 ID，将第二笔来源改为 SANDBOX-SMOKE-ORDER-ARCHIVE-20261201，并在 metadata 记录原标识、处理原因和时间；这是待用户确认的数据处理方案，尚未执行。[可审阅 SQL](legacy-smoke-reconciliation.sql) 含实体、数量、沙箱标记及关联退货预检，不会自动运行。

原应用另有 run_00725f163cfc4221 处于“客服已批准、任务待确认”，本次只读发现，未自动补执行。恢复应由原客服/管理员通过现有 recover API 核验 revision 和当前确认后继续，见 approval-recovery.md。

原部署 8765 未替换。新版镜像 aftercare-lab:risk-v1 和已验收桥接镜像已构建；可在独立 18765 演示工作台试用免费 demo，订单和账号与原库分离。原库升级还需要处理上述重复来源。当前 9000 被另一项目 MinIO 占用；宿主端口已可通过 COMMERCE_PORT 配置，原配置尚未改写。迁移后建议 19000，不能停止其他项目占用服务。

原业务卷、检查点、附件、账号、模型配置和 PostgreSQL 已备份到 .cache/backups/risk-v1-20261216-112913；manifest.json 记录文件大小和 SHA256，含密钥的备份不能提交或公开。旧镜像保留为 aftercare-lab:before-risk-v1、aftercare-commerce-medusa:before-risk-v1。

[升级与回退](reliability-upgrade.md) · [四策略协议](risk-routing-protocol.md) · [结果与失败复盘](risk-routing-results-20261216.md) · [现场演示](risk-routing-demo.md)
