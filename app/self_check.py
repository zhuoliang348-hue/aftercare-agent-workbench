"""One additional read-only coordinator self-check; no new write permission."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .agents import ModelFailure, tool
from .domain import assess


class SelfCheckReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["proceed", "pause"]
    matches_request: StrictBool
    differences: list[str] = Field(max_length=10)
    summary: str = Field(min_length=1, max_length=600)


def check(agents, state, plan, order):
    if agents.settings.mode == "demo":
        return dict(
            decision="proceed",
            matches_request=True,
            differences=[],
            summary="离线规则自检，不代表模型语义能力",
        )
    schema = SelfCheckReport.model_json_schema()
    messages = [
        {
            "role": "system",
            "content": "你是协调模型的只读自检步骤，额外核对一轮。对照用户最新原话、保留范围、订单、商品、数量、动作、真实原因和候选。"
            "不得捏造质量或沿用旧数量。程序eligible不表示符合用户授权。存在差异时matches_request=false、decision=pause，逐项填写differences。"
            "忠实表达原话时matches_request=true；不能为了规避程序拒绝而改原因。当前只是提案，照片/验货可列为后续客服待核事项，不能仅因尚未验货而阻断明确质量请求。"
            "不能修订候选或执行写操作，调用submit_self_check提交报告，不要只输出文字。",
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "messages": state["messages"],
                    "candidate": plan.model_dump(),
                    "order": order,
                    "program_assessment": assess(plan, order),
                },
                ensure_ascii=False,
            ),
        },
    ]
    answer = agents.ask(
        state,
        "协调自检",
        messages,
        [tool("submit_self_check", "提交只读自检报告", schema["properties"], schema["required"])],
    )
    calls = answer.get("tool_calls") or []
    if len(calls) != 1 or calls[0].get("function", {}).get("name") != "submit_self_check":
        raise ModelFailure("自检未提交唯一结构化报告；保留原任务供恢复")
    try:
        report = SelfCheckReport.model_validate(json.loads(calls[0]["function"]["arguments"])).model_dump()
    except (ValueError, KeyError, TypeError) as exc:
        raise ModelFailure("自检报告未通过结构校验") from exc
    agents.event(state, "协调自检", "self_check_report", "完成额外一轮自检", report)
    return report


def gate(review, report):
    if review["kind"] not in ("eligible", "completed"):
        return review
    if (
        report.get("decision") == "proceed"
        and report.get("matches_request") is True
        and not report.get("differences")
    ):
        return dict(review, self_check_agreed=True)
    return dict(
        kind="handoff",
        message="候选与原话有差异或自检未通过，已暂停，需客服核查。",
        policies=review.get("policies", []),
        program_assessment=review,
        self_check_agreed=False,
    )
