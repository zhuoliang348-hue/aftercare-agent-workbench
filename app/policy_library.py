"""Cited mainland-China policy reference library; retrieval is not legal adjudication."""

import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

VERSION = "cn-consumer-2026-12-01"
SOURCES = [
    {
        "id": "SAMR-7DAY",
        "title": "网络购买商品七日无理由退货暂行办法",
        "url": "https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/fgs/art/2023/art_26ca8fe29e184edd899fa0a7a060d935.html",
        "effective_from": "2017-03-15",
        "checked_at": "2026-12-01",
        "version_note": "官方公开文本，2020页面；条款摘要非全文",
    },
    {
        "id": "NPC-CPL",
        "title": "中华人民共和国消费者权益保护法",
        "url": "https://www.samr.gov.cn/zfjcj/tzgg/art/2023/art_615af9ed6bcd4974bf853dd2e02bc663.html",
        "effective_from": "2014-03-15",
        "checked_at": "2026-12-01",
        "version_note": "2013修正公开文本",
    },
    {
        "id": "SC-778",
        "title": "中华人民共和国消费者权益保护法实施条例",
        "url": "https://app.www.gov.cn/govdata/gov/202403/19/513111/article.html",
        "effective_from": "2024-07-01",
        "checked_at": "2026-12-01",
        "version_note": "国务院令第778号",
    },
]
ROWS = [
    (
        "CN01",
        "七日无理由退货",
        "网络购买适用商品可在法定期间内发出无理由退货通知。",
        "SAMR-7DAY",
        "第二、十条",
        "退货 无理由 七天",
    ),
    (
        "CN02",
        "期间起算",
        "七日期间自签收次日起算；应核对签收日期及申请日期。",
        "SAMR-7DAY",
        "第十条",
        "七天 签收 日期",
    ),
    (
        "CN03",
        "定作商品例外",
        "消费者定作商品不适用七日无理由退货；不因此免除质量责任。",
        "SAMR-7DAY",
        "第六条第一项",
        "刻字 定制",
    ),
    (
        "CN04",
        "鲜活易腐例外",
        "鲜活易腐商品不适用七日无理由退货。",
        "SAMR-7DAY",
        "第六条第二项",
        "生鲜 食品 易腐",
    ),
    (
        "CN05",
        "数字商品例外",
        "在线下载或消费者拆封的音像制品、软件等数字化商品属列明例外。",
        "SAMR-7DAY",
        "第六条第三项",
        "下载 软件 音像 数字",
    ),
    ("CN06", "报刊例外", "交付的报纸、期刊不适用七日无理由退货。", "SAMR-7DAY", "第六条第四项", "报纸 期刊"),
    (
        "CN07",
        "需购买确认的例外",
        "影响健康安全、激活贬损等性质例外须核查购买时确认，不能只凭拆封标签一概拒绝。",
        "SAMR-7DAY",
        "第七条",
        "卫生 拆封 激活 确认",
    ),
    (
        "CN08",
        "商品完好标准",
        "核查原有品质功能、配件和标识是否齐全。",
        "SAMR-7DAY",
        "第八条",
        "完好 配件 标识",
    ),
    (
        "CN09",
        "合理查验拆封",
        "为查验而打开包装或合理调试，不当然影响商品完好。",
        "SAMR-7DAY",
        "第八条",
        "拆封 查验 调试",
    ),
    (
        "CN10",
        "不合理使用",
        "超出查验需要的使用导致明显贬损，应按品类核验事实。",
        "SAMR-7DAY",
        "第九条",
        "使用 激活 贬损",
    ),
    (
        "CN11",
        "退货地址",
        "收到退货通知后应及时提供真实准确的退货地址和联系信息。",
        "SAMR-7DAY",
        "第十一条",
        "地址 联系人 电话",
    ),
    (
        "CN12",
        "保留退货凭证",
        "消费者应及时退回商品并保留退货凭证。",
        "SAMR-7DAY",
        "第十一条",
        "物流 凭证 寄回",
    ),
    (
        "CN13",
        "配件及赠品",
        "退回商品本身、配件及赠品；赠品无法返还时依规定核算。",
        "SAMR-7DAY",
        "第十二条",
        "赠品 配件 优惠券",
    ),
    (
        "CN14",
        "收货后退款",
        "商品完好时应在收到退回商品之日起七日内返还已支付价款。",
        "SAMR-7DAY",
        "第十三条",
        "收货 退款 时限",
    ),
    (
        "CN15",
        "退款路径",
        "退款一般比照购买时支付方式，不得未经明确同意自行指定其他方式。",
        "SAMR-7DAY",
        "第十四条",
        "原路 退款 支付",
    ),
    (
        "CN16",
        "积分及优惠券",
        "积分、券等按相应形式返还；有约定的可从约定。",
        "SAMR-7DAY",
        "第十五条",
        "积分 优惠券 代金券",
    ),
    (
        "CN17",
        "支付手续费",
        "信用卡手续费依具体支付及免除情况核实，不能直接假定全退或全扣。",
        "SAMR-7DAY",
        "第十六条",
        "信用卡 手续费",
    ),
    (
        "CN18",
        "实付金额",
        "退货价款以实际支出为准，不能直接采用标价或模型估算金额。",
        "SAMR-7DAY",
        "第十七条",
        "金额 实付 标价",
    ),
    (
        "CN19",
        "促销部分退货",
        "套装、满减部分退货可能影响优惠，应依交易时价格核算。",
        "SAMR-7DAY",
        "第十七条",
        "满减 套装 部分",
    ),
    (
        "CN20",
        "无理由运费",
        "无理由退货的寄回运费一般由消费者承担，双方另有约定的按约定执行。",
        "SAMR-7DAY",
        "第十八条",
        "运费 包邮",
    ),
    (
        "CN21",
        "退货方式",
        "不得限制消费者的退货方式；有偿上门取件需征得同意。",
        "SAMR-7DAY",
        "第十九条",
        "取件 上门 运费",
    ),
    (
        "CN22",
        "质量售后责任",
        "质量问题依国家规定及当事人约定处理退货、更换、修理；不能统一断言只有30天。",
        "NPC-CPL",
        "第二十四条",
        "质量 故障 损坏 维修 换货",
    ),
    (
        "CN23",
        "质量售后必要费用",
        "商品不符合质量要求，依法退货、更换或修理的，经营者承担运输等必要费用。",
        "NPC-CPL",
        "第二十四条",
        "质量 运费",
    ),
    (
        "CN24",
        "格式条款限制",
        "不得以格式条款等不合理排除或限制消费者权利。",
        "NPC-CPL",
        "第二十六条",
        "协议 免责 霸王条款",
    ),
    (
        "CN25",
        "履行售后承诺",
        "商家作出的售后等承诺应当履行；需保留交易时承诺证据。",
        "SC-778",
        "第十二条",
        "承诺 保修 售后",
    ),
    (
        "CN26",
        "禁止扩大例外",
        "不得擅自扩大不适用无理由退货范围；购买确认不得默认勾选。",
        "SC-778",
        "第十九条",
        "例外 默认 确认",
    ),
    (
        "CN27",
        "更优承诺",
        "经营者可作出更有利于消费者的退货承诺；必须有真实店铺依据。",
        "SAMR-7DAY",
        "第五条",
        "承诺 延长 退货",
    ),
]
ITEMS = [
    dict(
        id=i,
        title=t,
        text=text,
        source_id=source,
        article=article,
        tags=tags.split(),
        kind="statutory",
        auto_executable=False,
        version=VERSION,
    )
    for i, t, text, source, article, tags in ROWS
]


def search(query="", limit=40):
    terms = set(re.findall(r"[\w]+", query.lower()))

    def rank(item):
        haystack = item["title"] + item["text"]
        return sum(3 for tag in item["tags"] if tag in query) + sum(term in haystack for term in terms)

    return sorted(ITEMS, key=rank, reverse=True)[: max(1, min(limit, 40))]


router = APIRouter()


@router.get("/api/policy-library")
def library(query: str = ""):
    return {
        "version": VERSION,
        "scope": "中国大陆",
        "sources": SOURCES,
        "items": search(query),
        "warning": "条款摘要用于检索依据；事实、期限、承诺与执行资格须由程序及客服核验。",
    }


class Revision(BaseModel):
    policy_id: str = Field(max_length=40)
    note: str = Field(min_length=1, max_length=2000)
    reviewed: bool = False


@router.post("/api/admin/policy-library/revisions")
def revise(body: Revision, request: Request):
    user = getattr(request.state, "user", None)
    if not user or user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    if body.policy_id not in {item["id"] for item in ITEMS}:
        raise HTTPException(422, "未知政策编号")
    store = request.app.state.service.store
    stamp = datetime.now(timezone.utc).isoformat()
    with store.connect() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS policy_revisions(id INTEGER PRIMARY KEY,policy_id TEXT,note TEXT,reviewed INTEGER,actor TEXT,created_at TEXT)"
        )
        row = db.execute(
            "INSERT INTO policy_revisions(policy_id,note,reviewed,actor,created_at) VALUES(?,?,?,?,?)",
            (body.policy_id, body.note, int(body.reviewed), user["username"], stamp),
        )
        revision_id = row.lastrowid
    request.app.state.service.ops.audit(user["username"], "policy_revision", body.policy_id, body.note)
    return {
        "id": revision_id,
        **body.model_dump(),
        "created_at": stamp,
        "effect": "审核注释已保存，法条和执行规则未被改写",
    }
