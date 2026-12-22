"""Prioritize service tickets using only facts available to the running application."""


def execution_status(status, review_status, receipt, external):
    return {
        "approval": review_status or "not_reviewed",
        "local": "registered" if receipt else "not_registered",
        "external": external,
        "recovery_required": (
            review_status in ("approved", "rejected") and status in ("awaiting_approval", "retryable")
        ),
    }


def score_risk(
    *,
    status,
    plan=None,
    assessment=None,
    route_decision=None,
    policy_exception=False,
    has_settlement=False,
    review_status=None,
    execution=None,
    revision=1,
):
    plan, assessment = plan or {}, assessment or {}
    route_decision, execution = route_decision or {}, execution or {}
    readonly = plan.get("action") == "inquire"
    rules = (
        (
            "high",
            "待恢复对账",
            "按原业务键核对审批、本地回执与外部结果",
            execution.get("recovery_required")
            or execution.get("external") == "uncertain"
            or (status == "retryable" and execution.get("local") == "registered"),
        ),
        ("high", "团队分歧", "比对客户原话、程序核验与各 Agent 结论", assessment.get("team_agreed") is False),
        (
            "high",
            "人工接管",
            "查看人工转接原因与待补证据",
            status == "handoff" or route_decision.get("path") == "handoff",
        ),
        (
            "high",
            "质量核验",
            "核对凭证、签收信息与适用的质量售后责任",
            not readonly and plan.get("reason") == "quality",
        ),
        ("high", "定制/卫生例外", "核对商品性质、购买确认与完好事实", not readonly and policy_exception),
        (
            "medium",
            "自检差异",
            "复核候选方案是否与客户原话一致",
            assessment.get("self_check_agreed") is False,
        ),
        ("medium", "优惠分摊", "按交易时的结算明细核对实付、优惠与退款金额", not readonly and has_settlement),
        (
            "medium",
            "多轮改口",
            "核对最新诉求与当前版本确认",
            revision > 1
            or any("改口" in reason or "多轮" in reason for reason in route_decision.get("reasons", [])),
        ),
        ("medium", "执行中断", "先核对任务检查点及执行记录", status == "retryable"),
    )
    matched = [(level, tag, summary) for level, tag, summary, condition in rules if condition]
    if not matched:
        summary = (
            "核对客户确认及当前方案版本"
            if review_status in ("pending", "claimed")
            else "按常规规则核对当前诉求"
        )
        matched = [("low", "常规售后", summary)]
    return {
        "risk_level": matched[0][0],
        "risk_tags": [tag for _, tag, _ in matched],
        "risk_summary": matched[0][2] + "。",
    }
