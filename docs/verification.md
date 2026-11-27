# 验收记录

检查日期：2026-11-20。适用版本：v0.2.0。环境：Windows、Python 3.12、Edge、Docker Desktop。

| 检查 | 结果 | 复现入口或证据 |
| --- | --- | --- |
| Python 业务、恢复、并发、模型协议及评测测试 | 92 项通过 | `python -m pytest -q` |
| Python 静态检查和格式 | 通过 | `python -m ruff check app tests scripts`、`python -m ruff format --check app tests scripts` |
| 前端和浏览器脚本格式 | 通过 | Prettier 检查 `app/static/` 及浏览器检查脚本 |
| 免费离线回归 | 多 Agent 24 / 24 通过，模型调用 0 | [回归报告](../artifacts/offline-evaluation.json) |
| 独立演示服务的浏览器流程 | 12 项检查通过 | [浏览器报告](../artifacts/browser-report.json)；`node scripts/browser-check.cjs` |
| 合成模型响应的界面检查 | 15 项检查通过 | [模型页面报告](../artifacts/browser-model-report.json)；`node scripts/browser-model-check.cjs` |
| Docker 部署页面检查 | 10 项检查通过 | [部署页面报告](../artifacts/docker-ui.json)；`node scripts/browser-docker-check.cjs` |
| 桌面、手机及笔记本布局 | 无浏览器错误或页面横向溢出 | 浏览器检查包含 390px 手机及 1280px 笔记本视口 |
| 已有数据与配置保留 | 更新前后 6 个订单、3 笔回执、13 个任务及 `.env` 摘要一致 | API 数据与配置文件摘要核对 |
| 已保存任务的查看权限 | 当前不支持的处理方式仅供查看，不暴露执行确认凭据 | Python 测试、页面检查及现有任务逐项读取 |
| 当前部署与真实评测状态 | 服务正常，模型配置已加载，真实评测尚无报告 | `/api/health`、`/api/config`、`/api/model-evaluations` |

本次没有发起真实模型请求。合成响应测试验证结构化计划、角色卡片、分歧暂停、只读记录、停止操作、报告下载和手机布局，不代表真实模型能力。当前配置的理解效果需要另行运行隔离的真实模型评测。

浏览器业务流程使用临时数据库，覆盖部分退货、取消预览、撤回、政策例外、提交后超时、服务重启及复用原回执。部署检查仅启动免费隔离回归，核对工作台业务记录和真实评测记录保持不变。

当前部署截图：[工作台](../artifacts/docker-workbench.png)、[评测页](../artifacts/docker-evaluation.png)、[手机页面](../artifacts/docker-mobile.png)。

项目使用模拟支付、物流和人工状态，不以这些检查代表真实退款、发货或坐席交接已经完成。
