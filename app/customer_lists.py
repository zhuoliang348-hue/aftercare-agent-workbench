"""Customer-owned list visibility; business records and external orders are never purged."""

import json
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .store import now


class ListChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=100)
    action: Literal["delete", "restore"]


def run_block(run):
    if run["status"] not in {"completed", "rejected", "cancelled", "stale"}:
        return "申请尚在处理，请先完成或撤回申请"
    if run["review_status"] in {"pending", "claimed"}:
        return "客服正在复核，请先完成复核"
    return ""


def order_blocks(service, customer):
    blocked = {}
    for run in service.store.runs(customer) + service.store.runs(customer, deleted=True):
        if not run_block(run):
            continue
        snapshot = service.graph.get_state(service.config(run["id"])).values or {}
        order_ids = {snapshot.get("selected_order"), (snapshot.get("plan") or {}).get("order_id")}
        with service.store.connect() as db:
            has_jobs = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='background_jobs'"
            ).fetchone()
            row = (
                db.execute("SELECT payload FROM background_jobs WHERE run_id=?", (run["id"],)).fetchone()
                if has_jobs
                else None
            )
        if row:
            order_ids.add(json.loads(row[0]).get("selected_order"))
        for order_id in order_ids - {None, ""}:
            blocked[order_id] = "此订单有正在处理的售后申请，请先完成或撤回"
    return blocked


def records(service, customer, kind, deleted=False):
    with service.lock:
        rows = (
            service.store.orders(customer, deleted)
            if kind == "orders"
            else service.store.runs(customer, deleted)
        )
        blocks = order_blocks(service, customer) if kind == "orders" and not deleted else {}
        for row in rows:
            reason = (
                ""
                if deleted
                else (
                    blocks.get(row["id"], "")
                    if kind == "orders"
                    else run_block(row)
                )
            )
            row.update(can_delete=not reason, delete_block_reason=reason)
        return rows


def change(service, customer, kind, body):
    with service.lock:
        ids = list(dict.fromkeys(body.ids))
        if any(not item or len(item) > 100 for item in ids):
            raise ValueError("记录编号无效")
        # Validate the whole selection before changing any row.
        rows = {r["id"]: r for r in records(service, customer, kind, body.action == "restore")}
        for record_id in ids:
            if record_id not in rows:
                raise KeyError(record_id)
            if body.action == "delete" and not rows[record_id]["can_delete"]:
                raise ValueError(f"{record_id}：{rows[record_id]['delete_block_reason']}")
        with service.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for record_id in ids:
                if body.action == "delete":
                    db.execute(
                        "INSERT INTO customer_visibility VALUES(?,?,?,?)", (customer, kind, record_id, now())
                    )
                else:
                    db.execute(
                        "DELETE FROM customer_visibility WHERE customer_id=? AND kind=? AND record_id=?",
                        (customer, kind, record_id),
                    )
                db.execute(
                    "INSERT INTO audit(actor,action,target,detail,created_at) VALUES(?,?,?,?,?)",
                    (
                        customer,
                        f"customer_{body.action}_{kind}",
                        record_id,
                        "仅变更客户列表可见性；保留业务、审核及财务凭据",
                        now(),
                    ),
                )
        return {"changed": len(ids), "action": body.action}


def install(app, customer, service):
    dependency = Depends(customer)

    def update(kind, body, customer_id):
        try:
            return change(service(), customer_id, kind, body)
        except KeyError:
            raise HTTPException(404, "所选记录不存在于当前客户列表，请刷新后重试") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/orders/visibility")
    def orders(body: ListChange, customer_id=dependency):
        return update("orders", body, customer_id)

    @app.post("/api/runs/visibility")
    def runs(body: ListChange, customer_id=dependency):
        return update("runs", body, customer_id)
