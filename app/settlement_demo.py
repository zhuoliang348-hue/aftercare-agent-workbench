"""Explicit merchant sandbox checkout contract; independent of public historical invoices."""

import json
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from .settlement import checkout


def create(service, actor):
    with service.lock, service.store.connect() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS settlement_batches(id INTEGER PRIMARY KEY AUTOINCREMENT,created_at TEXT)"
        )
        stamp = datetime.now(timezone.utc)
        batch = db.execute(
            "INSERT INTO settlement_batches(created_at) VALUES(?)", (stamp.isoformat(),)
        ).lastrowid
        suffix = stamp.strftime("%Y%m%d") + f"{batch:06d}"
        oid = "O77" + suffix
        db.execute(
            "INSERT INTO orders VALUES(?,'C001','delivered',?,0)",
            (oid, (stamp - timedelta(days=1)).isoformat()),
        )
        for index, (name, price, quantity, serviced) in enumerate(
            [
                ("机械键盘（优惠结算）", 20000, 1, 0),
                ("USB-C 数据线（优惠结算）", 5000, 3, 1),
                ("赠品收纳袋", 0, 1, 0),
            ]
        ):
            db.execute(
                "INSERT INTO items VALUES(?,?,?,?,?,?,0,0)",
                ("I77" + suffix + str(index), oid, name, price, quantity, serviced),
            )
        order = service.store.order("C001", oid, db)
        ledger = checkout(
            order,
            coupon=3500,
            promotion=3500,
            points_discount=3500,
            points_used=3500,
            shipping=1000,
            gifts=(order["items"][2]["id"],),
            prior_refunded=3500,
            prior_points_returned=500,
        )
        db.execute("INSERT INTO order_settlements VALUES(?,?)", (oid, json.dumps(ledger, ensure_ascii=False)))
    service.ops.audit(
        actor, "settlement_demo", oid, "明示商家沙箱：现金255元，历史已退35元；优惠、积分及运费独立记录"
    )
    return {
        "order_id": oid,
        "customer_id": "C001",
        "note": "商品原价350元，券35元、满减35元、积分抵扣35元，另付运费10元；现金实付255元。历史一条数据线已退35元、待退两条，当前每条可退35元，另生成500积分待返指令。最后一件付费商品退回时附赠品并按约定退原运费。",
    }


def install(app):
    @app.post("/api/admin/settlement-orders", status_code=201)
    def seed(request: Request):
        user = getattr(request.state, "user", None)
        if not user or user["role"] != "admin":
            raise HTTPException(403, "需要管理员权限")
        return create(app.state.service, user["username"])
