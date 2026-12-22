"""Deterministic cash/asset quotes from immutable checkout facts, all money in minor units."""


def allocate(total, weights):
    """Largest-remainder allocation; stable index tie-break, exact sum, no floating point."""
    if type(total) is not int or total < 0 or any(type(w) is not int or w < 0 for w in weights):
        raise ValueError("结算金额和权重必须为非负整数")
    base = sum(weights)
    if not base:
        if total:
            raise ValueError("无付费商品，不能分摊优惠")
        return [0] * len(weights)
    parts = [total * w // base for w in weights]
    for i in sorted(range(len(weights)), key=lambda i: (-(total * weights[i] % base), i))[
        : total - sum(parts)
    ]:
        parts[i] += 1
    return parts


def checkout(
    order,
    *,
    coupon=0,
    promotion=0,
    points_discount=0,
    points_used=0,
    shipping=0,
    gifts=(),
    prior_refunded=0,
    prior_points_returned=0,
    prior_shipping_refunded=0,
):
    if any(
        type(n) is not int or n < 0
        for n in (
            coupon,
            promotion,
            points_discount,
            points_used,
            shipping,
            prior_refunded,
            prior_points_returned,
            prior_shipping_refunded,
        )
    ):
        raise ValueError("结算事实须使用非负整数分或积分数量")
    items = order["items"]
    if not set(gifts).issubset({i["id"] for i in items}) or prior_shipping_refunded > shipping:
        raise ValueError("赠品或历史运费退款记录无效")
    weights = [0 if i["id"] in gifts else i["price_cents"] * i["quantity"] for i in items]
    if coupon + promotion + points_discount > sum(weights):
        raise ValueError("优惠不能超过商品原价")
    coupon_parts = allocate(coupon, weights)
    remaining = [w - d for w, d in zip(weights, coupon_parts, strict=True)]
    promotion_parts = allocate(promotion, remaining)
    remaining = [w - d for w, d in zip(remaining, promotion_parts, strict=True)]
    point_parts = allocate(points_discount, remaining)
    point_counts = allocate(points_used, point_parts if points_discount else weights)
    lines = []
    for n, i in enumerate(items):
        lines.append(
            {
                "item_id": i["id"],
                "quantity": i["quantity"],
                "gross_cents": weights[n],
                "coupon_cents": coupon_parts[n],
                "promotion_cents": promotion_parts[n],
                "points_discount_cents": point_parts[n],
                "points_used": point_counts[n],
                "cash_paid_cents": remaining[n] - point_parts[n],
                "is_gift": i["id"] in gifts,
            }
        )
    cash = sum(i["cash_paid_cents"] for i in lines) + shipping
    if not 0 <= prior_refunded <= cash or not 0 <= prior_points_returned <= points_used:
        raise ValueError("历史退款或积分返还超过原始支付")
    return {
        "version": "checkout-v1",
        "source": "明示商家沙箱结算约定，非行业统一政策",
        "allocation": "优惠券按原价比例；满减按券后金额比例；积分抵扣按满减后金额比例；最大余数法分配到分",
        "discount_return_rule": "locked_original_allocation",
        "shipping_policy": "on_full_return",
        "gift_policy": "return_with_last_paid_item",
        "coupon_return_policy": "不折现；返券需券系统核实",
        "points_policy": "生成待返积分指令，不代表实际积分钱包已入账",
        "shipping_paid_cents": shipping,
        "cash_paid_cents": cash,
        "points_used": points_used,
        "prior_refunded_cents": prior_refunded,
        "prior_points_returned": prior_points_returned,
        "prior_shipping_refunded_cents": prior_shipping_refunded,
        "lines": lines,
    }


def portion(total, quantity, start, count):
    return total * (start + count) // quantity - total * start // quantity


def quote(order, item_id, quantity):
    ledger = order.get("settlement")
    item = next((i for i in order["items"] if i["id"] == item_id), None)
    if not item or quantity < 1 or quantity > item["quantity"] - item["serviced"]:
        raise ValueError("申请数量超出剩余可处理数量")
    if not ledger:
        return {
            "basis": "沙箱单价演示，订单未提供优惠结算明细",
            "cash_refund_cents": item["price_cents"] * quantity,
            "goods_cash_cents": item["price_cents"] * quantity,
            "shipping_refund_cents": 0,
            "points_to_return": 0,
            "gift_returns": [],
        }
    if (
        ledger["discount_return_rule"] != "locked_original_allocation"
        or ledger["shipping_policy"] not in ("never", "on_full_return")
        or ledger["gift_policy"] not in ("none", "return_with_last_paid_item")
    ):
        raise ValueError("返券、满减追扣、运费或赠品规则未明确，需要客服核实结算依据")
    line = next((r for r in ledger["lines"] if r["item_id"] == item_id), None)
    if not line or line["quantity"] != item["quantity"]:
        raise ValueError("订单商品与原始结算快照不一致")
    if line["is_gift"]:
        raise ValueError("赠品不单独折现退款；请核实关联付费商品的退货方案")

    def part(key):
        return portion(line[key], line["quantity"], item["serviced"], quantity)

    paid_ids = {r["item_id"] for r in ledger["lines"] if not r["is_gift"]}
    full = all(
        i["quantity"] - i["serviced"] - (quantity if i["id"] == item_id else 0) == 0
        for i in order["items"]
        if i["id"] in paid_ids
    )
    prior = order.get("refund_totals", {})
    shipping = (
        max(
            0,
            ledger["shipping_paid_cents"]
            - ledger.get("prior_shipping_refunded_cents", 0)
            - prior.get("shipping_reserved_cents", 0),
        )
        if full and ledger["shipping_policy"] == "on_full_return"
        else 0
    )
    gifts = (
        [
            {"item_id": i["id"], "name": i["name"], "quantity": i["quantity"] - i["serviced"]}
            for i in order["items"]
            if i["id"] not in paid_ids and i["quantity"] > i["serviced"]
        ]
        if full and ledger["gift_policy"] == "return_with_last_paid_item"
        else []
    )
    goods = part("cash_paid_cents")
    available = (
        ledger["cash_paid_cents"]
        - ledger["prior_refunded_cents"]
        - prior.get("approved_cash_reserved_cents", 0)
    )
    if goods + shipping > available:
        raise ValueError("本次退款超过订单剩余现金可退上限，需要核对历史退款")
    points = part("points_used")
    if points > ledger["points_used"] - ledger["prior_points_returned"] - prior.get("points_pending", 0):
        raise ValueError("本次积分返还超过剩余可返积分")
    return {
        "basis": ledger["allocation"],
        "gross_cents": item["price_cents"] * quantity,
        "coupon_cents": part("coupon_cents"),
        "promotion_cents": part("promotion_cents"),
        "points_discount_cents": part("points_discount_cents"),
        "goods_cash_cents": goods,
        "shipping_refund_cents": shipping,
        "cash_refund_cents": goods + shipping,
        "points_to_return": points,
        "points_status": "待积分系统处理",
        "gift_returns": gifts,
        "gift_note": "赠品一并创建退回申请，尚未验收" if gifts else "本次无需附带退回赠品",
        "coupon_note": ledger["coupon_return_policy"],
        "cash_paid_cents": ledger["cash_paid_cents"],
        "already_refunded_cents": ledger["prior_refunded_cents"]
        + prior.get("approved_cash_reserved_cents", 0),
        "historical_refunded_cents": ledger["prior_refunded_cents"],
        "approved_request_reserved_cents": prior.get("approved_cash_reserved_cents", 0),
        "remaining_cash_before_cents": available,
        "remaining_cash_after_cents": available - goods - shipping,
        "shipping_note": "按明示商家演练约定：全部付费商品退回时退原始运费；退回寄件费用另行核实",
    }
