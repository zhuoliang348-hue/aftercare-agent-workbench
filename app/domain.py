from datetime import datetime, timedelta, timezone

from .models import Plan
from .policies import POLICY_VERSION, get_policy, search_policies
from .routing import is_policy_inquiry
from .settlement import quote
from .store import now, uid


class StalePlan(Exception):
    pass


def assess(plan: Plan, order: dict | None, inquiry: str = ""):
    def result(kind, message, ids=(), policies=None, **extra):
        return {
            "kind": kind,
            "message": message,
            "policies": [get_policy(p) for p in ids] if policies is None else policies,
            "currency": (order or {}).get("currency", "CNY"),
            **extra,
        }

    if plan.action == "handoff":
        return result("handoff", "已转入人工处理队列，未执行任何订单变更。", ["P07"])
    if plan.action == "clarify":
        return result("needs_input", plan.question or "请说明想查询订单、退货、同款换货还是取消待发货订单。")
    if is_policy_inquiry(plan, inquiry) and (plan.inquiry_scope == "policy" or not order):
        policies = search_policies(inquiry, limit=3)
        answer = "\n".join(
            f"{p['text']}（依据《{p['source_label']}》{p['article']}）" if p.get("article")
            else f"{p['title']}：{p['text']}"
            for p in policies
        )
        return result("completed", answer, policies=policies)
    if not order:
        return result("needs_input", "请提供当前演示客户的有效订单号，例如 O1001。")
    if order.get("customer_deleted"):
        return result("rejected", "订单已从客户列表删除，请先在回收站恢复订单，再提交申请。")
    if plan.action == "inquire":
        status = {
            "pending": "待发货",
            "shipped": "已发货",
            "delivered": "已签收",
            "cancelled": "已取消",
            "historical": "历史交易（签收及售后状态未知）",
        }[order["status"]]
        return result(
            "completed", f"订单 {order['id']} 当前状态：{status}。可在订单面板查看商品及已处理数量。", ["P05"]
        )
    if order.get("source", {}).get("mode") == "history":
        return result(
            "handoff",
            "原始历史交易没有签收和售后核验信息，不能直接办理退货。请人工核实，或由管理员另建明确标注的演练副本。",
            ["P07"],
        )
    if plan.action == "cancel":
        if order["status"] != "pending":
            return result(
                "rejected", "只有待发货订单可以整单取消。已发货或已签收订单请按规则申请退换。", ["P05"]
            )
        amount = sum(i["price_cents"] * (i["quantity"] - i["serviced"]) for i in order["items"])
        if order.get("settlement"):
            amount = (
                order["settlement"]["cash_paid_cents"]
                - order["settlement"]["prior_refunded_cents"]
                - order.get("refund_totals", {}).get("cash_refunded_cents", 0)
            )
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
    if order.get("delivered_at"):
        signed = datetime.fromisoformat(order["delivered_at"])
        if signed.tzinfo is None:
            return result("handoff", "签收时间缺少时区，需要核实。")
        china = timezone(timedelta(hours=8))
        days = (datetime.now(china).date() - signed.astimezone(china).date()).days
    if days is None or days < 0:
        return result("handoff", "签收时间异常，需要人工核对。")
    if plan.reason == "quality":
        ids = ["P02", "P07"]
        if item["personalized"]:
            ids.append("P03")
        if item["hygiene_opened"]:
            ids.append("P04")
    else:
        if item["personalized"]:
            return result("rejected", "定制商品不支持无理由退换；如存在质量问题，请明确说明。", ["P03"])
        if item["hygiene_opened"]:
            return result(
                "handoff", "需核查卫生用品类别、购买时例外确认及商品完好事实，不能仅凭拆封拒绝。", ["P04"]
            )
        if days > 7:
            return result("rejected", "已超过签收后 7 天的无理由退换范围。", ["P01", "P08"])
        ids = ["P01", "P06", "P07"]
        if plan.action == "exchange":
            return result(
                "handoff", "个人原因换货需核查真实商家承诺，无理由退货规则不自动授予换货资格。", ["P08"]
            )
    if plan.action == "exchange":
        ids.append("P08")
    try:
        settlement = quote(order, item["id"], plan.quantity) if plan.action == "return" else None
    except ValueError as exc:
        return result("handoff", str(exc), ["P06", "P07"])
    amount = settlement["cash_refund_cents"] if settlement else 0
    return result(
        "eligible",
        "规则核验通过，等待你确认具体方案。",
        ids,
        amount_cents=amount,
        item_name=item["name"],
        settlement=settlement,
        requires_staff=plan.reason == "quality" or bool(order.get("source")) or bool(order.get("settlement")),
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
            "currency": assessment.get("currency", "CNY"),
        }
        db.execute(
            "INSERT INTO operations VALUES(:id,:run_id,:customer_id,:order_id,:item_id,:action,:quantity,:amount_cents,:created_at)",
            receipt,
        )
        if assessment.get("settlement"):
            import json

            receipt["settlement"] = assessment["settlement"]
            db.execute(
                "INSERT INTO operation_settlements VALUES(?,?)",
                (run_id, json.dumps(receipt["settlement"], ensure_ascii=False)),
            )
            for gift in receipt["settlement"].get("gift_returns", []):
                updated = db.execute(
                    "UPDATE items SET serviced=serviced+? WHERE id=? AND order_id=? AND quantity-serviced>=?",
                    (gift["quantity"], gift["item_id"], order["id"], gift["quantity"]),
                )
                if updated.rowcount != 1:
                    raise StalePlan("赠品剩余数量已变化，请重新核对")
        if plan.action == "cancel":
            db.execute("UPDATE orders SET status='cancelled',version=version+1 WHERE id=?", (order["id"],))
            db.execute("UPDATE items SET serviced=quantity WHERE order_id=?", (order["id"],))
        else:
            db.execute("UPDATE items SET serviced=serviced+? WHERE id=?", (plan.quantity, plan.item_id))
            db.execute("UPDATE orders SET version=version+1 WHERE id=?", (order["id"],))
        return dict(receipt, policy_version=POLICY_VERSION), False
