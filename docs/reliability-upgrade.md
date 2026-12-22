# 退货可靠性升级与回退

本轮独立沙箱已通过，原业务库因重复来源预检停止。不要把“源码已实现”“沙箱已通过”和“原库已升级”混为一谈。备份位置及待处理实体见 reliability-and-routing-audit.md。

## 增量数据库变更

integrations/medusa/migrations/001_aftercare_operations.sql 在事务中先检查存活原生订单的 aftercare_order_id、退货的 aftercare_operation_key 是否重复，重复则整体失败。再建立两个部分唯一索引、按订单有效退货索引、aftercare_operations 操作表和 aftercare_order_baselines 不可变基线表。没有清库、覆盖历史记录或自动去重。

启动时先执行官方 Medusa migration，再执行 node scripts/migrate-aftercare.cjs。桥接迁移器持有独立会话的迁移 advisory lock，退出时销毁连接释放；SQL 可重复执行。迁移加索引会锁表，较大真实库需维护窗口和在线索引方案，本沙箱未测生产大表停顿。

运行时按固定顺序获取 operation:key、order:source_order_id 的 PostgreSQL 会话锁，使用专用连接保持到查重、容量核算、原生成单及操作登记全部完成；finally 逆序解锁并释放。跨进程共享 PostgreSQL，不依赖 Python 全局锁。原生 metadata 唯一索引防止 RMA 已提交、操作表更新失败后同键重复成单。锁不覆盖绕开桥接的其他后台写入。

pending 表示已登记尝试；requested 表示已核实原生 ID；uncertain 表示无法确认；confirmed_absent 只代表维护人员完成严格的未执行核实，可以用相同键和相同摘要重试。客服 approved、本地 registered 和外部 requested 继续分别展示。

## 升级前

1. 停止接收新申请，等后台任务结束；备份主应用整个数据卷、PostgreSQL pg_dump、配置和旧镜像标签。文件备份包含密钥，不进入 Git。不能在写入中直接复制单个 SQLite 主文件而遗漏 WAL。
2. 运行迁移重复预检。当前两笔 SANDBOX-SMOKE-ORDER 必须经确认后人工处理来源别名并留痕，不能删除订单来让索引通过。
3. 在隔离实例执行后面的免费和沙箱回归，检查每个“只创建一次”断言均读取外部实体。

## 端口和启动

在 .env.commerce 中手工保留现有密钥，只追加或调整这两行（当前尚未执行）：

```dotenv
COMMERCE_PORT=19000
COMMERCE_URL=http://host.docker.internal:19000
```

第一行配置 Medusa 容器宿主端口；第二行供主应用容器连接。Node 原生模式的配置脚本同步生成 PORT，此时 Windows 主机调用应使用 http://127.0.0.1:19000。不要改动另一个项目的 MinIO 9000。

重复数据处理、备份和审核完成后，在 PowerShell 执行：

```powershell
Set-Location -LiteralPath 'D:\harness_demo'
powershell -ExecutionPolicy Bypass -File scripts/start-commerce.ps1 -ProxyUrl http://127.0.0.1:7897
powershell -ExecutionPolicy Bypass -File scripts/start.ps1
```

这会从锁文件常规构建。已验证依赖的快速本机方案是保留旧 latest 为 before-risk-v1，再将 aftercare-commerce-medusa:verification 标记为 latest 后用 -NoBuild 启动；不要在未备份旧镜像时覆盖标签。主应用可用已构建 risk-v1 标记为 local 后 -NoBuild。启动前确保绑定端口可用。

官方容器迁移失败时不要绕开 SQL 或放松唯一约束。健康检查用配置后的 /health，再登录验证 /api/config 出现四种策略。先用新建演示批次做一笔退货，检查 approved / registered / requested 与原生 ID。没有迁移成功前不得接收外部写入。

## 未知结果的恢复

客户端始终以 return:<run_id> 精确 GET 回查。存在实体时，再 POST 相同内容核验摘要并补齐远程操作记录；没有实体且没有操作记录时才允许第一次提交。有 pending/uncertain/requested 记录却没有实体时停止，不能自动视作未执行。GET 失败或旧桥接不支持 exact=true 时保持 uncertain。

维护人员需在停写窗口检查原操作表、原生退货 metadata、关联订单全部记录、服务日志和在途事务。若能证明从未创建原生实体且无在途写入，可在持有相同操作/订单锁的受审计事务中将原键 pending/uncertain 改为 confirmed_absent，保存核实依据，再恢复原任务。不要删除操作记录、修改摘要或创建新业务键。无法证明时保留 uncertain 并人工核对。对于已 requested 却原生实体丢失的情况，先调查删除/数据恢复，不能直接重提。

取消原生 RMA 后，容量统计不再占用该单；原业务键仍指向原取消单，不能拿同键改内容。财务历史缺少现金占用快照时停止人工对账，不默认历史退款为零。

## 回退

先暂停外部写入，保留新数据、操作表、唯一索引、检查点和审计。不要 drop 表/索引，也不要把升级前备份直接覆盖已产生新交易的库。主应用可回退旧镜像进行只读查看；旧桥接有 take:1000 漏查缺陷，不应恢复其写入能力。若必须完整恢复旧快照，先保留当前库并对账，确保没有新交易被丢弃。

本次旧部署未替换，不需要执行回退。原应用备份后已恢复运行；原电商 PostgreSQL 为预检启动，Medusa 旧容器仍停止。

## 免费与隔离沙箱命令

```powershell
$env:NO_PROXY='localhost,127.0.0.1,host.docker.internal'
python -B scripts/verify_strategies.py
python -B scripts/verify_revision_approval.py
python -B scripts/verify_strategies_ui.py
docker compose -f compose.verification.yaml up -d --build medusa medusa-secondary
python -B scripts/verify_bridge.py
$env:VERIFICATION_COMMERCE_URL='http://127.0.0.1:19001'
$env:VERIFICATION_COMMERCE_TOKEN='isolated-verification-only'
$env:VERIFICATION_STRATEGY='adaptive'
python -B scripts/verify_revision_approval.py --medusa
```

verify_bridge.py 仅使用硬编码 verification 容器及 19001/19003，真实创建测试实体和测试库故障触发器，结束移除触发器，订单保留核验，不连接原业务库。首次需要先运行 python -B scripts/seed_bridge_verification.py 生成 1003 组原生夹具；现有证据不得覆盖，详见 verification.md。verify_revision_approval.py 默认 MockTransport，--medusa 创建真实沙箱单，不能用于商家生产服务。全程 0 次模型调用、0 笔资金退款。
