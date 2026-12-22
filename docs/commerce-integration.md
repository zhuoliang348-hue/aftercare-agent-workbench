# 独立电商后端接入

本项目接入官方开源 Medusa 2.18.0 的 Order Module。后端使用独立 PostgreSQL，实际创建 Medusa Order 和 Return 实体，外部退货申请不是退款成功。未连接真实资金、库存履约或物流公司。

来源：https://github.com/medusajs/medusa-starter-default ，固定提交 `9565d9d5487e470137c63824fe58c59a2098bde8`，MIT 许可见 `integrations/medusa/LICENSE`。官方模块定义及 SDK 由固定 npm 依赖和 lockfile 提供。

## 本机启动

先启动 Docker Desktop，然后在项目根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start-commerce.ps1
```

脚本创建独立 `.env.commerce` 随机凭据，保留主应用 `.env`；默认启动完整 Docker 模式，数据库只绑定本机 55432，Medusa 只绑定本机 9000。检查地址为 `http://localhost:9000/health`。沙箱数据库显式使用非 SSL 连接，避免容器内数据库主机名触发框架的远程 SSL 默认值。

主应用在 Docker 中时使用 `COMMERCE_URL=http://host.docker.internal:9000`，本机 Python 则为 `http://localhost:9000`。`COMMERCE_BRIDGE_TOKEN` 来自 `.env.commerce`。通过两个 env-file 启动主应用可保持原模型配置：

```powershell
docker compose --env-file .env --env-file .env.commerce up -d --build
```

直接使用 Compose 启动：

```powershell
docker compose --env-file .env.commerce -f compose.commerce.yaml --profile full up -d --build
```

需要代理拉取镜像时，可为启动进程指定 `-ProxyUrl http://127.0.0.1:7897`，不会改写全局代理。如果选择本机 Node 与 Docker PostgreSQL 的混合模式，可显式使用 `-Native`；该模式通过 TypeScript 编译器避开 Windows SWC 原生缓存限制。两种启动模式共用数据库，不能同时占用 9000 端口。

## 支持范围

`app/commerce.py` 提供 `Commerce(store)`：

- `sync_order(order)`：将当前工作台沙箱订单导入 Medusa；相同源订单编号重复导入复用原对象。
- `submit(receipt, order)`：仅为退货动作创建 Medusa Return，使用 `return:<run_id>` 外部操作键。
- `operation(run_id)`：读取本地外部操作状态和后端单号。
- `snapshot()`：读取最多 1000 条实际 Medusa 订单和退货，仅供展示，不能用于判定未执行。
- GET `/aftercare?source_order_id=...` 或 `?operation_key=...`：精确回查，不受列表页限制。

桥接端点 `/aftercare` 使用随机 Bearer token。调用原生 Medusa Order Module 写入；通过 PostgreSQL advisory lock 串行处理同一业务键，查询数据库中原始 JSON metadata 补充模块投影，避免元数据被总额序列化覆盖而丢失去重依据。

本地 outbox 记录 `requested`（退货申请单已建立）、`uncertain`（需要查询确认）、`unsupported`（不支持的外部动作）。网络失败不声称业务失败或退款成功；重试先查询同一外部操作键。取消和换货当前明确为不支持外部执行，不会伪造后端回执。

## 接入状态核对

检查 `http://localhost:9000/health` 与主应用健康状态。通过工单详情核对本地回执和外部RMA编号，检查所选商品、数量与币种；同一任务的恢复应复用原业务键和已存在的外部结果。英国公开数据演练副本保留GBP价格和来源元信息，本地合成订单使用CNY。

当前是开源系统沙箱接入，不代表商家生产上线、仓库验货或真实资金退款完成。已有订单和退货记录由Docker数据卷持久化，不要通过删除数据卷来清理项目测试文件。

## 本轮可靠性与端口更新

业务查询使用 metadata 索引、唯一约束和持久操作摘要，按订单完整统计历史占用。迁移、未知结果恢复、原库重复预检及回退见 [升级指南](reliability-upgrade.md)。当前默认宿主端口仍为 9000；如已被 MinIO 等服务占用，在 .env.commerce 配置 COMMERCE_PORT=19000，并为容器主应用配置 COMMERCE_URL=http://host.docker.internal:19000。本机 Native 模式显式使用同一端口参数。
