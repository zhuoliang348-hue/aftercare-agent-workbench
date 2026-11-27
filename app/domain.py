from .models import Plan
from .policies import POLICY_VERSION, get_policy
from .store import now, uid


class StalePlan(Exception):
    pass


def assess(plan: Plan, order: dict | None):
    def result(kind, message, ids=(), **extra):
        return {"kind": kind, "message": message, "policies": [get_policy(p) for p in ids], **extra}

    if plan.action == "handoff":
        return result("handoff", "已转入人工处理队列，未执行任何订单变更。", ["P07"])
    if plan.action == "clarify":
        return result("needs_input", plan.question or "请说明想查询订单、退货、同款换货还是取消待发货订单。")
    if not order:
        return result("needs_input", "请提供当前演示客户的有效订单号，例如 O1001。")
    if plan.action == "inquire":
        status = {"pending": "待发货", "shipped": "已发货", "delivered": "已签收", "cancelled": "已取消"}[
            order["status"]
        ]
        return result(
            "completed", f"订单 {order['id']} 当前状态：{status}。可在订单面板查看商品及已处理数量。", ["P05"]
        )
    if plan.action == "cancel":
        if order["status"] != "pending":
            return result(
                "rejected", "只有待发货订单可以整单取消。已发货或已签收订单请按规则申请退换。", ["P05"]
            )
        amount = sum(i["price_cents"] * (i["quantity"] - i["serviced"]) for i in order["items"])
        return result(
            "eligible",
            "可取消待发货订单。请核对整单取消方案。",
            ["P05", "P07"],
            amount_cents=amount,
            item_name="整单商品",
        )
    item = next((i for i in order["items"] if i["id"] == plan.item_id), None)
    if not item:
        return result(
            "needs_input", "请说明要处理哪一种商品，可提供商品名或商品编号。一次申请处理一种商品。", ["P06"]
        )
    if order["status"] != "delivered":
        return result(
            "rejected", "退换货需要商品已签收；待发货可申请取消，运输中的商品暂不支持退换。", ["P05"]
        )
    if plan.quantity > item["quantity"] - item["serviced"]:
        return result("rejected", "申请数量超过当前剩余可处理数量，可能已由其他售后申请处理。", ["P06"])
    if plan.reason == "unknown":
        return result(
            "needs_input",
            "请补充售后原因：商品有损坏、故障等质量问题，还是不喜欢、买错等个人原因？",
            ["P01", "P02"],
        )
    days = order["delivered_days"]
    if days is None or days < 0:
        return result("handoff", "签收时间异常，需要人工核对。")
    if plan.reason == "quality":
        if days > 30:
            return result("handoff", "质量问题已超过 30 天自动处理范围，请转人工核实。", ["P02"])
        ids = ["P02", "P07"]
        if item["personalized"]:
            ids.append("P03")
        if item["hygiene_opened"]:
            ids.append("P04")
    else:
        if item["personalized"]:
            return result("rejected", "定制商品不支持无理由退换；如存在质量问题，请明确说明。", ["P03"])
        if item["hygiene_opened"]:
            return result("rejected", "已拆封卫生用品不支持无理由退换。", ["P04"])
        if days > 7:
            return result("rejected", "已超过签收后 7 天的无理由退换范围。", ["P01", "P08"])
        ids = ["P01", "P06", "P07"]
    if plan.action == "exchange":
        ids.append("P08")
    amount = item["price_cents"] * plan.quantity if plan.action == "return" else 0
    return result(
        "eligible", "规则核验通过，等待你确认具体方案。", ids, amount_cents=amount, item_name=item["name"]
    )


def commit_operation(store, customer, run_id, plan, expected_version):
    """Receipt + business change are atomic. Replays return the same receipt."""
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        previous = store.receipt(run_id, db)
        if previous:
            return previous, True
        order = store.order(customer, plan.order_id, db)
        if not order or order["version"] != expected_version:
            raise StalePlan("订单已发生变更，当前确认已失效。请根据最新订单创建新的申请。")
        assessment = assess(plan, order)
        if assessment["kind"] != "eligible":
            raise StalePlan(assessment["message"])
        receipt = {
            "id": uid("AS"),
            "run_id": run_id,
            "customer_id": customer,
            "order_id": plan.order_id,
            "item_id": plan.item_id if plan.action != "cancel" else None,
            "action": plan.action,
            "quantity": plan.quantity
            if plan.action != "cancel"
            else sum(i["quantity"] - i["serviced"] for i in order["items"]),
            "amount_cents": assessment["amount_cents"],
            "created_at": now(),
        }
        db.execute(
            "INSERT INTO operations VALUES(:id,:run_id,:customer_id,:order_id,:item_id,:action,:quantity,:amount_cents,:created_at)",
            receipt,
        )
        if plan.action == "cancel":
            db.execute("UPDATE orders SET status='cancelled',version=version+1 WHERE id=?", (order["id"],))
            db.execute("UPDATE items SET serviced=quantity WHERE order_id=?", (order["id"],))
        else:
            db.execute("UPDATE items SET serviced=serviced+? WHERE id=?", (plan.quantity, plan.item_id))
            db.execute("UPDATE orders SET version=version+1 WHERE id=?", (order["id"],))
        return dict(receipt, policy_version=POLICY_VERSION), False
