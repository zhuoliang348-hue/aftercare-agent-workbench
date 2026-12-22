"""Offline, attributed imports of real transaction samples into isolated replay batches."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from .store import now

DATA = Path(__file__).resolve().parent.parent / "datasets" / "uci-online-retail"
REPLAY_NOTE = (
    "英国真实历史交易的中国规则演练副本；不是中国真实售后工单。保留原商品、数量及GBP价格，不换汇。"
    "签收日期、演示账号映射、商品完好及非例外商品条件为演练设定；没有真实质检、退款原因或审批标签。"
)


def assets():
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    content = (DATA / "records.json").read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest["records_sha256"]:
        raise ValueError("公开订单样本校验失败，停止导入")
    return manifest, json.loads(content)


def catalog():
    manifest, records = assets()
    return {
        "source": manifest,
        "replay_note": REPLAY_NOTE,
        "preview": records["sales"][:3],
        "cancellation_preview": records["cancellation_invoices"],
        "modes": {
            "history": "原始历史：日期和币种不变；缺少签收信息，只能查询及人工核实。",
            "replay": "业务演练：新建独立副本，假设昨日签收并满足商品完好条件，按中国规则演练；需人工复核。",
        },
    }


class ImportOrders(BaseModel):
    mode: Literal["history", "replay"] = "history"
    count: int = Field(default=6, ge=1, le=12, strict=True)
    request_id: str = Field(min_length=8, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")


def import_orders(service, actor, body):
    manifest, records = assets()
    with service.lock, service.store.connect() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS dataset_imports (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "request_id TEXT UNIQUE NOT NULL, params TEXT NOT NULL, result TEXT, created_at TEXT NOT NULL)"
        )
        params = json.dumps({"mode": body.mode, "count": body.count}, sort_keys=True)
        previous = db.execute(
            "SELECT params,result FROM dataset_imports WHERE request_id=?", (body.request_id,)
        ).fetchone()
        if previous:
            if previous["params"] != params:
                raise ValueError("同一导入请求编号不能用于不同参数")
            return dict(json.loads(previous["result"]), reused=True)
        batch = db.execute(
            "INSERT INTO dataset_imports(request_id,params,created_at) VALUES(?,?,?)",
            (body.request_id, params, now()),
        ).lastrowid
        created = []
        for index, group in enumerate(records["sales"][: body.count], 1):
            order_id = f"O88{batch:06d}{index:03d}"
            lines = group["lines"]
            # Source buyers are public anonymous IDs. These local accounts are role-play identities.
            source_buyer = lines[0]["customer_id"]
            customer = "C001" if int(source_buyer) % 2 else "C002"
            delivered = (
                (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
                if body.mode == "replay"
                else None
            )
            db.execute(
                "INSERT INTO orders VALUES(?,?,?,?,0)",
                (order_id, customer, "delivered" if body.mode == "replay" else "historical", delivered),
            )
            mappings = []
            for item_index, line in enumerate(lines, 1):
                item_id = f"I88{batch:06d}{index:03d}{item_index:02d}"
                cents = int(Decimal(line["unit_price"]) * 100)
                db.execute(
                    "INSERT INTO items VALUES(?,?,?,?,?,0,0,0)",
                    (item_id, order_id, line["description"], cents, line["quantity"]),
                )
                mappings.append(
                    {"item_id": item_id, "source_row": line["source_row"], "stock_code": line["stock_code"]}
                )
            source = {
                "dataset_id": manifest["id"],
                "dataset_name": manifest["name"],
                "source_url": manifest["source_url"],
                "license": manifest["license"],
                "mode": body.mode,
                "batch_id": batch,
                "invoice_no": group["invoice_no"],
                "invoice_date": lines[0]["invoice_date"],
                "country": lines[0]["country"],
                "currency": "GBP",
                "source_customer_id": source_buyer,
                "account_mapping": "公开匿名客户编号奇数映射C001、偶数映射C002，仅供角色演练，不代表实际账号归属",
                "assumptions": ["昨日签收", "商品完好", "非定制且不属于无理由退货例外", "中国大陆规则演练"]
                if body.mode == "replay"
                else [],
                "scope": REPLAY_NOTE
                if body.mode == "replay"
                else "真实历史交易；缺少签收和售后事实，不可自动办理。",
                "original_lines": lines,
                "item_mapping": mappings,
            }
            db.execute(
                "INSERT INTO order_sources VALUES(?,?,?)",
                (order_id, manifest["id"], json.dumps(source, ensure_ascii=False)),
            )
            created.append(
                {"order_id": order_id, "customer_id": customer, "source_invoice": group["invoice_no"]}
            )
        result = {
            "batch_id": batch,
            "dataset_id": manifest["id"],
            "mode": body.mode,
            "orders": created,
            "order_ids": [r["order_id"] for r in created],
            "currency": "GBP",
            "reused": False,
            "note": "导入追加独立批次；不重置旧订单。原始取消票据只保留在来源预览，不生成待退款订单。",
        }
        db.execute("UPDATE dataset_imports SET result=? WHERE id=?", (json.dumps(result), batch))
    service.ops.audit(
        actor,
        "dataset_import",
        str(batch),
        json.dumps({"dataset": manifest["id"], "mode": body.mode, "orders": result["order_ids"]}),
    )
    return result


def install_order_datasets(app):
    @app.get("/api/datasets/orders")
    def source_catalog():
        return catalog()

    @app.post("/api/admin/dataset-orders", status_code=201)
    def ingest(body: ImportOrders, request: Request):
        user = getattr(request.state, "user", None)
        if not user or user["role"] != "admin":
            raise HTTPException(403, "需要管理员权限")
        try:
            return import_orders(app.state.service, user["username"], body)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
