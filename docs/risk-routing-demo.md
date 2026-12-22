# 新版现场演示

## 当前可打开的位置

本轮独立免费演示台：[客户](http://localhost:18765/?workspace=customer)、[客服](http://localhost:18765/operations?workspace=support)、[管理员](http://localhost:18765/operations?workspace=admin)。它使用独立账号和数据卷、demo 规则理解、真实隔离 Medusa/PostgreSQL。原 8765 部署未替换，原库迁移需先处理重复测试来源；不要混用两套账号。

读取新演示台随机账户（在本机查看，勿分享密码）：

```powershell
Set-Location -LiteralPath 'D:\harness_demo'
$dockerExe=Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin\docker.exe'
& $dockerExe compose -f compose.verification.yaml --profile ui exec -T app python -c "from pathlib import Path; print(Path('/data/local-accounts.txt').read_text())"
```

停止后可重新启动：

```powershell
& $dockerExe compose -f compose.verification.yaml --profile ui up -d --no-build
```

不要使用 down -v；保留原库、演示库和验收实体。新机器没有已有 Medusa 依赖镜像时，应先用集成目录标准 Dockerfile 从 package-lock 构建；verification Dockerfile 复用本机已经安装的依赖。

## 演示一：普通申请与复杂改口

1. 管理员点击“新建演示批次”，记录 C001 普通商品订单及商品 ID。客户刷新选中它。
2. 点击“新申请”后选择 adaptive，发送：`订单号 数据线商品ID 不想要，退货 数量1。` 用实际 O… / I… 编号替换。明确使用“不想要”和“数量1”，因为此独立实例为有限句式 demo。
3. 核查区应显示请求 adaptive、实际 self_check，理由“信息明确的普通写请求”，展开自检报告。在 demo 中报告标注“离线规则自检”，不要称为真实模型推理。
4. 新建另一个申请，重新选择 adaptive（新申请默认 multi），发送：`订单号 数据线商品ID 买错了，申请退货：原本退2条数据线，最终改成退1条，键盘保留。`
5. 实际路径应变为 multi，显示原话改口、多种商品等原因，并出现政策/订单核查及协调汇总。核对最终只退一条。
6. 两条路径客户确认前均无本地回执；确认后由客服打开工单、接单并批准。核对 approval=approved、local=registered、external=requested 以及 RMA 编号。它不代表资金到账。

本次已在部署后的 18765 API 实际走通 adaptive→self_check→客户确认→客服批准→原生 RMA，0 次模型调用。另保留一条“不支持句式先澄清、未创建回执”的探测记录。真实模型四组表现以冻结报告为准，不能用 demo 证明语义准确率。

## 演示二：提交后超时恢复

客户发起一个新的普通申请，打开“恢复实验”并勾选“提交后模拟一次响应超时”，继续确认和客服批准。此开关模拟本地事务提交后的应答故障；任务进入可恢复状态，原回执不会删除。

由原审批客服在同一任务使用“恢复原审批执行 / 回查结果”。比较恢复前后的 run_id、回执编号和原 return:<run_id>，核对外部只创建一张 RMA。不要重新建申请规避恢复，也不要把本地应答故障说成真实支付接口超时。

若要展示更强的外部提交后丢回执窗口，运行下面的独立验收：

```powershell
$env:NO_PROXY='localhost,127.0.0.1,host.docker.internal'
python -B scripts/verify_bridge.py
```

该脚本在测试库用触发器令“原生 RMA 成功后的操作登记”失败，确实重启一个 Medusa 容器，再重建本地客户端；回查暂时离线部分用 MockTransport 503 模拟，恢复连接后返回原 RMA，并直接查 PostgreSQL 数量为 1。测试触发器结束即移除，不在原业务库运行。

## 如何讲实验

先展示 [完整结果](risk-routing-results-20261216.md)，明确四组都用同一模型和上限，实际开销不同。本次一次自检端到端 72/72、固定候选明确拦截 36/36；专家多 Agent 对应 65/72、30/36，还有核查未完成，不能说多 Agent 总体更准。

可用于面试的一句话：**我实现了带版本审批、持久风险路由和跨进程幂等恢复的售后 Agent 工作台，在真实 Medusa 沙箱验证了 20 并发只成一单及提交后恢复，并用 576 条合成轨迹比较四种策略，依据实测保留多种复核选项，而不是预设多 Agent 一定更好。**
