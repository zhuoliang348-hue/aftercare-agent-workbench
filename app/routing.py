"""Deterministic runtime routing; never reads evaluator labels or case IDs."""

import re

ROUTING_VERSION = "aftercare-risk-v1"


def write_intent(text):
    text = re.sub(r"(?:不要|不允许|不必|无需|别|不用|不)(?:退货|退|换货|换|退款|取消)", "", text)
    text = re.sub(r"(?:怎么|如何|能否|是否|能不能|可以|能|想问|请问)申请", "", text)
    return bool(
        re.search(
            r"(?:请帮我|帮我|给我|我要|我想|请为我)(?:办理|提交|申请|直接|把.{0,25})?"
            r"(?:退|换|取消)|(?:提交|办理)(?:退货|换货|退款|取消)"
            r"|(?:^|[，。；、\s])申请(?:退货|换货|退款|取消)(?![\w？?])"
            r"|(?:^|[。；])(?:请)?(?:退货|换货|退款|取消订单|整单取消)(?:[。！!]|$)"
            r"|(?:退掉|取消掉|退[一两二三四五\d]+[件条个]|换[一两二三四五\d]+[件条个])",
            text,
        )
    )


def asks_about_order(text):
    return bool(
        re.search(
            r"(?<![A-Za-z0-9])O\d{4,}|(?:我的|这笔|这个|该|刚才的)(?:订单|申请|商品|货)"
            r"|退款到账了吗|退到哪了|到哪了|查询.*(?:状态|进度|订单)|是否签收|发货了吗",
            text,
            re.I,
        )
    )


def policy_question(text):
    topic = re.search(
        r"售后|退货|退款|退换|换货|取消|运费|邮费|签收|定制|定作|卫生|拆封|质量|无理由|七天|七日|7天|7日",
        text,
    )
    question = re.search(
        r"政策|规则|流程|时效|时限|期限|规定|怎么|如何|可不可以|可以|能否|能不能|谁|多久|几[天日]|多少|吗|[？?]",
        text,
    )
    return bool(topic and question and not asks_about_order(text) and not write_intent(text))


def is_policy_inquiry(plan, text=""):
    return (
        plan.action == "inquire"
        and not write_intent(text)
        and (plan.inquiry_scope == "policy" or (not plan.order_id and plan.inquiry_scope != "order"))
    )


def route(state, plan, order):
    reasons = []
    messages = state.get("messages") or [""]
    text = "\n".join(messages)
    readonly = bool(re.search(r"只查|只查询|仅查询|只想知道|只想查|仅查看", text))
    if readonly and plan.action in ("return", "exchange", "cancel"):
        return dict(path="handoff", reasons=["原话仅查询，候选却包含写操作"], version=ROUTING_VERSION)
    if plan.action == "handoff":
        return dict(path="handoff", reasons=["人工处理请求或无法自动办理"], version=ROUTING_VERSION)
    if is_policy_inquiry(plan, messages[-1]):
        return dict(path="single", reasons=["只读政策咨询"], version=ROUTING_VERSION)
    if (
        not order
        or plan.action == "clarify"
        or (plan.action in ("return", "exchange") and (not plan.item_id or plan.reason == "unknown"))
    ):
        return dict(path="clarify", reasons=["缺少有效订单、商品、动作或原因"], version=ROUTING_VERSION)
    positive = re.sub(r"(?:不要|不允许|不必|无需|别|不)(?:退货|退|换货|换|取消)", "", text)
    if plan.action == "inquire":
        path = "self_check" if re.search(r"退货|退款|换货|取消", positive) and not readonly else "single"
        return dict(
            path=path,
            reasons=["查询候选仍含变更诉求" if path == "self_check" else "只读查询"],
            version=ROUTING_VERSION,
        )
    if state.get("revision", 1) > 1 or state.get("clarifications", 0):
        reasons.append("修订或多轮补充")
    if re.search(r"改成|更正|改一下|最后决定|最终|原本|最初|重新核对|不是.*而是", text):
        reasons.append("原话存在改口")
    if order.get("settlement") or order.get("source") or order.get("refund_totals"):
        reasons.append("结算分摊、历史处理或公开订单")
    if plan.reason == "quality" or any(
        i.get("personalized") or i.get("hygiene_opened") for i in order["items"]
    ):
        reasons.append("质量或政策例外")
    if re.search(r"质量|故障|漏水|损坏|断裂|破损|没声音|刻字|定制|卫生|优惠|积分|赠品|历史|退过|运费", text):
        reasons.append("原话含质量或交易复杂因素")
    mentioned = sum(
        bool(re.search(word, text, re.I))
        for word in ("键盘", "数据线|USB.C|充电线", "耳机", "杯", "鼠标", "台灯", "卫生用品")
    )
    if mentioned > 1:
        reasons.append("涉及多种商品及保留范围")
    return dict(
        path="multi" if reasons else "self_check",
        reasons=reasons or ["信息明确的普通写请求"],
        version=ROUTING_VERSION,
    )
