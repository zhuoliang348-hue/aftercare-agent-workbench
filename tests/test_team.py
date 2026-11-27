import json

import httpx
import pytest

from app.config import Settings
from app.model_evaluation import ModelEvaluations, check_row
from app.models import CreateRun, ResumeRun
from app.workflow import Aftercare


def response(name, args):
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c",
                                "type": "function",
                                "function": {"name": name, "arguments": json.dumps(args)},
                            }
                        ],
                    }
                }
            ],
            "usage": {"total_tokens": 100},
        },
    )


def team_client(payloads, policy_override=None, order_override=None, synthesis="proceed", fail_once=None):
    failed = False

    def handler(request):
        nonlocal failed
        body = json.loads(request.content)
        payloads.append(body)
        names = {t["function"]["name"] for t in body["tools"]}
        read = any(m["role"] == "tool" for m in body["messages"])
        if "submit_plan" in names:
            return (
                response(
                    "submit_plan",
                    {
                        "action": "return",
                        "order_id": "O1001",
                        "item_id": "I1002",
                        "quantity": 1,
                        "reason": "change_mind",
                    },
                )
                if read
                else response("get_order", {"order_id": "O1001"})
            )
        if "search_policies" in names:
            finding = {
                "decision": "eligible",
                "matches_request": True,
                "policy_ids": ["P01"],
                "summary": "七日内允许部分退货",
            }
            return (
                response("submit_report", {**finding, **(policy_override or {})})
                if read
                else response("get_policy", {"policy_id": "P01"})
            )
        if "get_order" in names:
            if fail_once and not failed:
                failed = True
                return httpx.Response(429, json={"error": "rate limited"})
            finding = {
                "decision": "eligible",
                "matches_request": True,
                "order_id": "O1001",
                "order_version": 0,
                "amount_cents": 4900,
                "summary": "数据线剩余2条，本次处理1条",
            }
            return (
                response("submit_report", {**finding, **(order_override or {})})
                if read
                else response("get_order", {"order_id": "O1001"})
            )
        return response("submit_report", {"decision": synthesis, "summary": "已汇总两份报告"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def settings(path, **kwargs):
    return Settings(path, mode="llm", model="test", api_key="secret", **kwargs)


def start(svc):
    return svc.start("C001", CreateRun(message="买错了，退一条数据线，键盘保留", order_id="O1001"))


def test_independent_agent_contexts_and_reports_control_approval(tmp_path):
    payloads = []
    svc = Aftercare(settings(tmp_path), team_client(payloads))
    try:
        run = start(svc)
        assert run["status"] == "awaiting_approval" and run["assessment"]["team_agreed"]
        assert run["model_calls"] == 7 and run["call_limit"] == 12
        assert (
            len(payloads[2]["messages"]) == len(payloads[4]["messages"]) == len(payloads[6]["messages"]) == 2
        )
        assert {t["function"]["name"] for t in payloads[2]["tools"]} == {
            "get_policy",
            "search_policies",
            "submit_report",
        }
        assert {t["function"]["name"] for t in payloads[4]["tools"]} == {"get_order", "submit_report"}
        assert {t["function"]["name"] for t in payloads[6]["tools"]} == {"submit_report"}
        assert not svc.store.receipts("C001")
        final = svc.resume("C001", run["id"], ResumeRun(approve=True, approval_token=run["approval_token"]))
        assert final["receipt"]["amount_cents"] == 4900 and final["model_calls"] == 7
    finally:
        svc.close()


@pytest.mark.parametrize(
    "policy,order,synthesis",
    [
        ({"decision": "rejected"}, None, "proceed"),
        ({"matches_request": False}, None, "proceed"),
        (None, {"amount_cents": 9999}, "proceed"),
        (None, {"order_version": 99}, "proceed"),
        (None, None, "pause"),
    ],
)
def test_disagreement_or_wrong_money_never_reaches_confirmation(tmp_path, policy, order, synthesis):
    svc = Aftercare(settings(tmp_path), team_client([], policy, order, synthesis))
    try:
        run = start(svc)
        assert run["status"] == "handoff" and run["assessment"]["team_agreed"] is False
        assert run["approval_token"] is None and not svc.store.receipts("C001")
    finally:
        svc.close()


def test_specialist_failure_recovers_at_its_checkpoint_after_restart(tmp_path):
    payloads = []
    svc = Aftercare(settings(tmp_path), team_client(payloads, fail_once=True))
    run = start(svc)
    assert run["status"] == "retryable" and run["next_nodes"] == ["fulfillment"]
    assert "policy" in run["team"]
    svc.close()
    svc = Aftercare(settings(tmp_path), team_client(payloads))
    try:
        final = svc.retry("C001", run["id"])
        assert final["status"] == "awaiting_approval" and final["model_calls"] == 8
        assert (
            sum(
                "search_policies" in {t["function"]["name"] for t in p["tools"]}
                and "submit_report" in {t["function"]["name"] for t in p["tools"]}
                for p in payloads
            )
            == 2
        )
        assert len([e for e in final["events"] if e["kind"] == "plan"]) == 1
    finally:
        svc.close()


def test_team_budget_is_shared_by_all_roles(tmp_path):
    svc = Aftercare(settings(tmp_path, team_max_calls=5), team_client([]))
    try:
        run = start(svc)
        assert run["status"] == "retryable" and run["model_calls"] == 5
        assert run["next_nodes"] == ["fulfillment"] and not svc.store.receipts("C001")
    finally:
        svc.close()


def test_specialist_cannot_cite_unretrieved_policy(tmp_path):
    svc = Aftercare(settings(tmp_path), team_client([], policy_override={"policy_ids": ["P99"]}))
    try:
        run = start(svc)
        assert run["status"] == "retryable" and not run["team"]
        assert any(e["kind"] == "tool_error" for e in run["events"])
        assert not svc.store.receipts("C001")
    finally:
        svc.close()


def test_policy_agent_cannot_read_orders_or_invoke_write_tools(tmp_path):
    responses = [
        response("get_order", {"order_id": "O1001"}),
        response(
            "submit_plan",
            {"action": "return", "order_id": "O1001", "item_id": "I1002", "reason": "change_mind"},
        ),
        response("get_order", {"order_id": "O1001"}),
        response("refund_now", {"amount": 99999}),
        response("refund_now", {"amount": 99999}),
        response("refund_now", {"amount": 99999}),
    ]

    def handler(request):
        return responses.pop(0)

    svc = Aftercare(settings(tmp_path), httpx.Client(transport=httpx.MockTransport(handler)))
    try:
        run = start(svc)
        assert run["status"] == "retryable" and run["next_nodes"] == ["policy"]
        assert (
            len([e for e in run["events"] if e["actor"] == "政策核查 Agent" and e["kind"] == "tool_error"])
            == 4
        )
        assert not [e for e in run["events"] if e["actor"] == "政策核查 Agent" and e["kind"] == "tool"]
        assert not svc.store.receipts("C001")
    finally:
        svc.close()


def test_model_approval_cannot_override_program_rejection(tmp_path):
    svc = Aftercare(settings(tmp_path), team_client([]))
    # Business state can change independently of model reports.
    with svc.store.connect() as db:
        db.execute("UPDATE items SET serviced=quantity WHERE id='I1002'")
    try:
        run = start(svc)
        assert run["status"] == "rejected" and run["approval_token"] is None
        assert not svc.store.receipts("C001")
    finally:
        svc.close()


@pytest.mark.parametrize("strategy,expected_calls", [("single", 2), ("multi", 7)])
def test_evaluation_runs_only_the_selected_strategy_with_isolated_orders(tmp_path, strategy, expected_calls):
    def runner(config, case, budget, strategy):
        return check_row(config, case, budget, team_client([]), strategy=strategy)

    manager = ModelEvaluations(settings(tmp_path), runner)
    try:
        manager.start(["colloquial"], 20, strategy)
        manager.thread.join(20)
        job = manager.view()["job"]
        assert job["status"] == "completed" and job["summary"]["passed"] == 1
        assert [row["strategy"] for row in job["cases"]] == [strategy]
        assert job["summary"]["model_calls"] == expected_calls
        assert job["total_runs"] == 1 and not (tmp_path / "business.sqlite3").exists()
    finally:
        manager.close()
