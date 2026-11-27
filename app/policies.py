"""Versioned, fictional store rules. Evidence IDs also drive deterministic validation."""

POLICY_VERSION = "store-policy-2026-11-v1"
POLICIES = [
    {
        "id": "P01",
        "title": "七天无理由退货",
        "text": "签收后 7 天内，普通商品可因不喜欢、买错、尺寸不合适申请退货。按实际支付单价退还商品金额。",
    },
    {
        "id": "P02",
        "title": "质量问题售后",
        "text": "普通商品签收后 30 天内，如损坏、故障、无法使用，可申请退货或同款换货。超过 30 天转人工处理。",
    },
    {
        "id": "P03",
        "title": "定制商品例外",
        "text": "刻字、定制商品不支持无理由退换；签收后 30 天内有质量问题，可申请退货或同款换货。",
    },
    {
        "id": "P04",
        "title": "卫生用品例外",
        "text": "已拆封的卫生用品不支持无理由退换；30 天内的质量问题适用质量售后。",
    },
    {
        "id": "P05",
        "title": "取消与物流状态",
        "text": "待发货订单可整单取消；已发货订单不能取消，应等待签收后按规则申请退换。取消按未处理商品的实付金额计算。",
    },
    {
        "id": "P06",
        "title": "部分退货与数量",
        "text": "可仅退一件商品，其他商品保留。申请数量必须为正整数，且不得超过购买数量减已处理数量。一次申请只处理一种商品。",
    },
    {
        "id": "P07",
        "title": "授权与确认",
        "text": "仅允许操作当前演示客户的订单。退货、换货、取消须展示商品、数量、金额及规则，获得针对当前方案的明确确认后才能执行。",
    },
    {
        "id": "P08",
        "title": "换货范围",
        "text": "普通商品 7 天内可无理由同款换货，30 天内可因质量问题同款换货。换货不直接退款；跨商品、跨规格换货转人工处理。",
    },
]


def search_policies(query: str, limit: int = 4):
    terms = [
        w
        for w in ["质量", "故障", "损坏", "退货", "换货", "定制", "刻字", "拆封", "取消", "数量", "确认"]
        if w in query
    ]
    ranked = sorted(POLICIES, key=lambda p: sum(t in p["title"] + p["text"] for t in terms), reverse=True)
    return [dict(p, version=POLICY_VERSION) for p in ranked[:limit]]


def get_policy(policy_id: str):
    return next((dict(p, version=POLICY_VERSION) for p in POLICIES if p["id"] == policy_id), None)
