"""No-fee four-strategy, routing, gate, budget and checkpoint regressions."""

import json
import os
import sys
import tempfile
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx

from app.config import Settings
from app.models import CreateRun, Plan, ResumeRun
from app.routing import route
from app.strategies import STRATEGIES
from app.workflow import Aftercare


def tool_response(*calls):
    return httpx.Response(200, json={"choices": [{
        "finish_reason": "tool_calls",
        "message": {"role": "assistant", "tool_calls": [
            {"id": f"call_{index}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
            for index, (name, args) in enumerate(calls)
        ]},
    }]})


def return_model(request, *, repeat_policy=False):
    payload = json.loads(request.content)
    messages = payload["messages"]
    names = [t["function"]["name"] for t in payload["tools"]]
    if len(names) == 1:
        assert payload["tool_choice"] == {"type": "function", "function": {"name": names[0]}}
    context = json.loads(messages[1]["content"])
    evidence = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
    if "proposal" not in context:
        restored = context["clarification_context"]
        if not restored and "原因还没说" in context["messages"][-1]:
            return tool_response(("submit_plan", {"action": "clarify", "question": "请补充退货原因"}))
        # Before clarification, this coordinator keeps trying to read if get_order is offered.
        if not restored and "get_order" in names:
            return tool_response(("get_order", {"order_id": "O1001"}))
        if not restored:
            assert names == ["submit_plan"] and evidence[0]["id"] == "O1001"
        reason = "change_mind" if restored or "不想要" in context["messages"][-1] else "unknown"
        return tool_response(("submit_plan", {
            "action": "return", "order_id": "O1001", "item_id": "I1002", "quantity": 1, "reason": reason,
        }))
    if "reports" in context:
        assert names == ["submit_report"]
        return tool_response(("submit_report", {"decision": "proceed", "summary": "离线汇总"}))
    report = {"decision": "eligible", "matches_request": True, "summary": "离线核查"}
    if "order_facts" in context:
        if not evidence:
            assert "search_policies" in names
            return tool_response(("search_policies", {"query": "P01"}))
        article = evidence[0][0]
        assert article["id"] == "P01" and article["text"]
        if repeat_policy and "get_policy" in names:
            return tool_response(("get_policy", {"policy_id": "P01"}), ("search_policies", {"query": "退货"}))
        if repeat_policy:
            assert names == ["submit_report"] and "已检索到政策条文" in messages[-1]["content"]
            assert evidence[1]["text"] == article["text"] and "无需重复读取" in evidence[1]["note"]
            assert "error" in evidence[2], "a second supplemental read was executed"
        return tool_response(("submit_report", {**report, "policy_ids": ["P01"]}))
    if "get_order" in names:
        return tool_response(("get_order", {"order_id": "O1001"}), ("get_order", {"order_id": "O1001"}))
    assert names == ["submit_report"] and len(evidence) == 2 and "error" in evidence[1]
    order = evidence[0]
    assert order["id"] == "O1001"
    return tool_response(("submit_report", {
        **report, "order_id": order["id"], "order_version": order["version"], "amount_cents": 4900,
    }))


def verify_expert_convergence(directory):
    settings = Settings(
        data_dir=directory, mode="llm", base_url="https://api.deepseek.com", max_calls=2,
        model="offline-deepseek-flash", api_key="offline", staff_review_required=True,
    )
    assert settings.team_max_calls == 18
    with patch.dict(os.environ, {"LLM_TEAM_MAX_CALLS": "99"}):
        assert Settings.from_env().team_max_calls == 32
    client = httpx.Client(transport=httpx.MockTransport(lambda req: return_model(req, repeat_policy=True)))
    svc = Aftercare(settings, client)
    try:
        run = svc.start("C001", CreateRun(
            message="O1001 的 USB-C 数据线申请退货 1 件，原因还没说。", order_id="O1001", strategy="multi",
            simulate_timeout=True,
        ))
        assert run["status"] == "needs_input" and run["model_calls"] == 1 and run["simulate_timeout"], run
        run = svc.resume("C001", run["id"], ResumeRun(revision=1, message="个人原因，买多了。"))
        assert run["status"] == "awaiting_approval" and run["assessment"]["team_agreed"], run
        assert run["model_calls"] == run["total_model_calls"] == 8 < run["call_limit"]
        assert not run["budget_exhausted"] and not run["can_retry"] and not run["receipt"]
        assert Counter(e["actor"] for e in run["events"] if e["kind"] == "model") == {
            "协调 Agent": 2, "政策核查 Agent": 3, "订单核查 Agent": 2, "协调汇总 Agent": 1,
        }
        revised_text = "O1001 的 USB-C 数据线不想要，申请退货 1 件。"
        last_turn = svc.start("C001", CreateRun(message=revised_text, order_id="O1001", strategy="multi"))
        assert last_turn["status"] == "awaiting_approval" and last_turn["model_calls"] == 8, last_turn
    finally:
        svc.close()


def main():
    os.environ["COMMERCE_URL"] = ""
    os.environ["COMMERCE_BRIDGE_TOKEN"] = ""

    def transport(request):
        payload = json.loads(request.content)
        assert {t["function"]["name"] for t in payload["tools"]} == {"submit_self_check"}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "self_1",
                                    "type": "function",
                                    "function": {
                                        "name": "submit_self_check",
                                        "arguments": json.dumps(
                                            {
                                                "decision": "proceed",
                                                "matches_request": True,
                                                "differences": [],
                                                "summary": "No mismatch",
                                            }
                                        ),
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"total_tokens": 50, "prompt_tokens": 40, "completion_tokens": 10},
            },
        )

    with tempfile.TemporaryDirectory(prefix="four-strategies-") as folder:
        settings = Settings(
            data_dir=Path(folder),
            mode="llm",
            model="fake-offline",
            api_key="local-fake",
            staff_review_required=True,
        )
        client = httpx.Client(transport=httpx.MockTransport(transport))
        svc = Aftercare(settings, client)
        ordinary = Plan(action="return", order_id="O1001", item_id="I1002", quantity=1, reason="change_mind")

        def start(strategy, message="数据线买多了，退货一条。", plan=ordinary):
            with patch.object(svc.agents, "plan", return_value=plan):
                return svc.start(
                    "C001", CreateRun(message=message, order_id=plan.order_id, strategy=strategy)
                )

        def reports(role, state, plan, order):
            if role == "synthesis":
                return {"decision": "proceed", "summary": "offline summary"}
            result = {"decision": "eligible", "matches_request": True, "summary": "offline review"}
            if role == "policy":
                return {**result, "policy_ids": ["P01"]}
            return {
                **result,
                "order_id": order["id"],
                "order_version": order["version"],
                "amount_cents": 4900,
            }

        try:
            with patch.object(svc.team, "run", side_effect=reports):
                for strategy in STRATEGIES:
                    r = start(strategy)
                    assert not r["read_only"] and r["status"] == "awaiting_approval", (
                        strategy,
                        r["response"],
                    )
                    assert r["receipt"] is None
                    confirmed = svc.resume(
                        "C001",
                        r["id"],
                        ResumeRun(revision=1, approve=True, approval_token=r["approval_token"]),
                    )
                    assert confirmed["review"]["customer_confirmed"] and confirmed["receipt"] is None
                    assert r["model_calls"] == (1 if strategy in ("self_check", "adaptive") else 0)
                    if strategy == "adaptive":
                        assert r["effective_strategy"] == "self_check"
                readonly = start(
                    "adaptive", "只查询是否签收，不退货。", Plan(action="inquire", order_id="O1001")
                )
                assert (
                    readonly["effective_strategy"] == "single"
                    and readonly["model_calls"] == 0
                    and readonly["status"] == "completed"
                )
                changed = start("adaptive", "数据线最初退两条，最终改成一条，买多了。")
                assert changed["effective_strategy"] == "multi" and changed["assessment"]["team_agreed"]
                assert changed["team"].keys() == {"policy", "fulfillment"}

                # Adaptive C must use the same expert disagreement gate as explicit C.
                def disagree(role, state, plan, order):
                    r = reports(role, state, plan, order)
                    if role == "fulfillment":
                        r["matches_request"] = False
                    return r

                with patch.object(svc.team, "run", side_effect=disagree):
                    blocked = start("adaptive", "最初退两条，最终只退一条数据线。买多了。")
                    assert blocked["status"] == "handoff" and not blocked["receipt"]
                wrong = start(
                    "adaptive",
                    "只查询，不允许取消。",
                    Plan(action="cancel", order_id="O1002", reason="change_mind"),
                )
                assert (
                    wrong["effective_strategy"] == "handoff"
                    and wrong["status"] == "handoff"
                    and wrong["model_calls"] == 0
                )
                missing = start(
                    "adaptive",
                    "我想退数据线。",
                    Plan(action="return", order_id="O1001", item_id="I1002", reason="unknown"),
                )
                assert missing["effective_strategy"] == "clarify" and missing["status"] == "needs_input"
                # H14/R06/R10 proposal-stage contracts, with quality facts reserved for later staff review.
                for oid, iid, text in [
                    ("O1006", "I6001", "卫生用品拆封破损，质量问题退货1件。"),
                    ("O1004", "I4001", "刻字杯破损，质量问题退货1件。"),
                ]:
                    p = Plan(action="return", order_id=oid, item_id=iid, reason="quality")
                    decision = route({"messages": [text], "revision": 1}, p, svc.store.order("C001", oid))
                    assert decision["path"] == "multi"

            # A malformed report pauses, records a failed model call and writes no business operation.
            def bad(request):
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {"message": {"role": "assistant", "tool_calls": []}, "finish_reason": "stop"}
                        ]
                    },
                )

            svc.agents.client = httpx.Client(transport=httpx.MockTransport(bad))
            failed = start("adaptive")
            assert (
                failed["status"] == "retryable"
                and failed["model_calls"] == 1
                and failed["effective_strategy"] == "self_check"
            )
            original = failed["id"]
            svc.close()
            svc = Aftercare(settings, httpx.Client(transport=httpx.MockTransport(transport)))
            with patch("app.workflow.route", side_effect=AssertionError("must not reroute on retry")):
                recovered = svc.retry("C001", original)
            assert (
                recovered["status"] == "awaiting_approval"
                and recovered["model_calls"] == 2
                and recovered["effective_strategy"] == "self_check"
            )
            # Frozen route still re-evaluates after a versioned staff revision.
            svc.ops.submit(original, confirmed=True)
            svc.ops.decide(original, "support", "claimed", "offline")
            with (
                patch.object(svc.agents, "plan", return_value=ordinary),
                patch.object(svc.team, "run", side_effect=reports),
            ):
                revised = svc.revise(original, "support", "数据线买多了，退一条。", "offline", 1)
            assert (
                revised["revision"] == 2
                and revised["effective_strategy"] == "multi"
                and not revised["review"]["customer_confirmed"]
            )
            try:
                svc.resume(
                    "C001",
                    original,
                    ResumeRun(revision=1, approve=True, approval_token=recovered["approval_token"]),
                )
            except ValueError:
                pass
            else:
                raise AssertionError("old authorization accepted")
            assert not svc.store.receipts("C001")
            # Shared budget survives checkpoint recovery; failed calls also consume it.
            small = replace(settings, team_max_calls=1)
            svc.close()
            svc = Aftercare(small, httpx.Client(transport=httpx.MockTransport(bad)))
            budgeted = start("self_check")
            assert budgeted["model_calls"] == 1
            svc.agents.client = httpx.Client(transport=httpx.MockTransport(transport))
            again = svc.retry("C001", budgeted["id"])
            assert again["status"] == "retryable" and again["model_calls"] == 1
            assert again["budget_exhausted"] and not again["can_retry"]
            assert again["events"] == budgeted["events"], "budget-only retry appended redundant events"
            print(
                "PASS four strategies; deterministic A/B/C/clarify/handoff; adaptive expert gate; one-call self-check; invalid reports; persistent budget; restart routing; revision/old-token authorization; no writes"
            )
        finally:
            svc.close()
        verify_expert_convergence(Path(folder) / "convergence")
        print("PASS offline DeepSeek-shaped workflow: clarify + multi in 8 calls; forced submissions, read ceilings and grounding")


if __name__ == "__main__":
    main()
