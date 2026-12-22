"""Execution references: statutory sources and explicitly labelled application constraints."""

import re

from .policy_library import ITEMS, SOURCES

POLICY_VERSION = "cn-consumer-2026-12-01"
POLICIES = [
    {
        "id": "P01",
        "title": "七天无理由退货",
        "text": "法定无理由退货期限自签收次日起算七日，适用商品须完好；按实际支付金额核算。依据：七日无理由退货暂行办法第八、十、十七条。",
    },
    {
        "id": "P02",
        "title": "质量问题售后",
        "text": "质量问题按国家规定及交易约定核实退货、更换或修理责任，不能统一设定30天期限。质量事实、保修承诺须客服审核。依据：消费者权益保护法第二十四条。",
    },
    {
        "id": "P03",
        "title": "定制商品例外",
        "text": "消费者定作商品属于七日无理由退货法定例外，但质量责任仍应核实。依据：七日无理由退货暂行办法第六条及消保法第二十四条。",
    },
    {
        "id": "P04",
        "title": "卫生用品例外",
        "text": "健康安全、激活贬损等性质例外须核查商品类别、购买确认及完好事实；不能只凭拆封一概拒绝。依据：暂行办法第七至九条、实施条例第十九条。",
    },
    {
        "id": "P05",
        "title": "取消与物流状态",
        "text": "应用沙箱约束：仅支持待发货整单取消，按未处理商品实付金额计算；运输中请求转人工核实拦截，不代表所有平台法律规则。",
    },
    {
        "id": "P06",
        "title": "部分退货与数量",
        "text": "应用交易约束：每笔请求处理一种商品，数量为正整数且不超过剩余可处理数量。满减、赠品、运费需另核算，不能只按标价退款。依据：暂行办法第十二、十七、十八条。",
    },
    {
        "id": "P07",
        "title": "授权与确认",
        "text": "应用授权约束：仅操作登录客户所属订单；退货、换货、取消须展示方案并明确确认。质量及证据不明请求另须客服复核。",
    },
    {
        "id": "P08",
        "title": "换货范围",
        "text": "七日无理由退货不等于法定无理由换货。个人原因换货须真实商家承诺；质量换货须客服审核，同款换货不直接退款；跨规格请求转人工。",
    },
]

for policy in POLICIES:
    policy["kind"] = "application" if policy["id"] in ("P05", "P06", "P07", "P08") else "statutory_reference"
POLICIES.extend(ITEMS)


SOURCES_BY_ID = {source["id"]: source for source in SOURCES}
RULE_SOURCES = {
    "P01": ["SAMR-7DAY"],
    "P02": ["NPC-CPL"],
    "P03": ["SAMR-7DAY", "NPC-CPL"],
    "P04": ["SAMR-7DAY", "SC-778"],
    "P05": [],
    "P06": ["SAMR-7DAY"],
    "P07": [],
    "P08": ["NPC-CPL", "SAMR-7DAY"],
}
for policy in POLICIES:
    is_law = policy["id"].startswith("CN")
    source_ids = [policy["source_id"]] if is_law else RULE_SOURCES[policy["id"]]
    policy.update(
        category="law_reference" if is_law else "store_rule",
        category_label="国家法规与官方依据" if is_law else "平台/店铺执行规则",
        source_label=SOURCES_BY_ID[source_ids[0]]["title"] if is_law else "Aftercare Lab 售后规则",
        source_ids=source_ids,
        source_urls=[SOURCES_BY_ID[source_id]["url"] for source_id in source_ids],
    )

# Put the provision that answers the question ahead of tangential matches.
TOPICS = (
    (r"运费|邮费|谁承担|谁出|谁付", ("CN20", "CN23")),
    (r"定制|定作|刻字", ("P03", "CN03")),
    (r"卫生|个护|拆封|开封", ("P04", "CN07", "CN09")),
    (r"质量|故障|损坏|破损|瑕疵", ("P02", "CN22")),
    (r"退款.{0,10}(?:多久|多长|时限|时效|流程|时间|到账)|原路|退款流程", ("CN14", "CN15", "CN18")),
    (r"退款|退差价|满减|优惠|积分", ("CN18", "CN19", "CN16")),
    (r"寄回|退货流程|退货地址|退货凭证|验收", ("CN11", "CN12", "CN14")),
    (r"换货|同款", ("P08", "CN22")),
    (r"(?:七|7)[天日]|无理由|签收.{0,4}(?:时效|期限)", ("P01", "CN02")),
    (r"取消|待发货|物流", ("P05",)),
)


def filter_policies(query="", category="all"):
    terms = query.casefold().split()
    return [
        policy
        for policy in POLICIES
        if (category == "all" or policy["category"] == category)
        and all(term in policy_text(policy) for term in terms)
    ]


def policy_text(policy):
    return " ".join(
        [policy["id"], policy["title"], policy["text"], policy["source_label"], *policy.get("tags", [])]
    ).casefold()


def search_policies(query: str, limit: int = 4):
    primary, related = [], []
    for pattern, ids in TOPICS:
        if not re.search(pattern, query):
            continue
        if ids[0] == "CN20":
            if "无理由" in query:
                ids = ("CN20", "CN01")
            elif re.search(r"质量|故障|损坏|破损|瑕疵", query):
                ids = ("CN23",)
        primary.append(ids[0])
        related.extend(ids[1:])
    exact = filter_policies(query) if query.strip() else []
    ids = dict.fromkeys([*(p["id"] for p in exact), *primary, *related])
    if not ids:
        keywords = ("退货", "售后", "数量", "赠品", "确认", "报纸", "生鲜", "软件", "保修")
        ranked = sorted(
            POLICIES,
            key=lambda p: sum(word in query and word in policy_text(p) for word in keywords),
            reverse=True,
        )
        ids = dict.fromkeys(p["id"] for p in ranked)
    return [get_policy(policy_id) for policy_id in list(ids)[:limit]]


def get_policy(policy_id: str):
    return next((dict(p, version=POLICY_VERSION) for p in POLICIES if p["id"] == policy_id), None)
