import json
import secrets
import sqlite3
import threading
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .agents import Agents, ModelFailure
from .domain import StalePlan, assess, commit_operation
from .models import Plan
from .store import Store
from .team import Team, team_gate


class State(TypedDict, total=False):
    run_id: str
    customer_id: str
    messages: list[str]
    selected_order: str | None
    strategy: str
    simulate_timeout: bool
    plan: dict
    team: dict
    synthesis: dict
    assessment: dict
    order_version: int
    approval_token: str
    approved: bool
    status: str
    response: str
    clarifications: int
    receipt: dict


class Aftercare:
    """Single-process graph runner. Durable graph state and atomic business writes are separate."""

    def __init__(self, settings, client=None, call_guard=None):
        self.settings = settings
        self.store = Store(settings.data_dir)
        self.agents = Agents(self.store, settings, client, call_guard)
        self.team = Team(self.agents)
        self.conn = sqlite3.connect(settings.data_dir / "checkpoints.sqlite3", check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.saver = SqliteSaver(self.conn)
        self.saver.setup()
        # Serialize invocation and checkpoint reads in this lightweight single-worker deployment.
        self.lock = threading.RLock()
        graph = StateGraph(State)
        graph.add_node("plan", self._plan)
        graph.add_node("policy", self._policy)
        graph.add_node("fulfillment", self._fulfillment)
        graph.add_node("synthesize", self._synthesize)
        graph.add_node("review", self._review)
        graph.add_node("clarify", self._clarify)
        graph.add_node("approval", self._approval)
        graph.add_node("execute", self._execute)
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "policy")
        graph.add_edge("policy", "fulfillment")
        graph.add_edge("fulfillment", "synthesize")
        graph.add_edge("synthesize", "review")
        graph.add_conditional_edges(
            "review",
            lambda s: (
                "clarify"
                if s["status"] == "needs_input"
                else "approval"
                if s["status"] == "awaiting_approval"
                else END
            ),
        )
        graph.add_edge("clarify", "plan")
        graph.add_conditional_edges("approval", lambda s: "execute" if s["approved"] else END)
        graph.add_edge("execute", END)
        self.graph = graph.compile(checkpointer=self.saver, name="aftercare")

    def close(self):
        self.agents.client.close()
        self.conn.close()

    def config(self, run_id):
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 30}

    def _plan(self, state):
        plan = self.agents.plan(state)
        self.store.event(
            state["run_id"],
            "协调 Agent" if self.settings.mode == "llm" else "演示协调器",
            "plan",
            "形成待核验方案",
            plan.model_dump(),
        )
        return {"plan": plan.model_dump(), "status": "running", "team": {}, "synthesis": {}}

    def _policy(self, state):
        plan = Plan.model_validate(state["plan"])
        order = self.store.order(state["customer_id"], plan.order_id) if plan.order_id else None
        if state["strategy"] == "multi":
            if self.team.needed(plan, order):
                return {"team": {"policy": self.team.run("policy", state, plan, order)}}
            self.store.event(
                state["run_id"],
                "Harness",
                "route",
                "先澄清或完成只读查询",
                "当前方案无需提交订单变更，暂不委派专项核查。",
            )
            return {"team": {}}
        self.store.event(
            state["run_id"],
            "Harness",
            "route",
            "使用单 Agent 路径",
            "由协调 Agent 理解诉求，后台核验业务规则并等待必要确认。",
        )
        return {}

    def _fulfillment(self, state):
        if state.get("strategy") == "multi" and state.get("team", {}).get("policy"):
            plan = Plan.model_validate(state["plan"])
            order = self.store.order(state["customer_id"], plan.order_id)
            report = self.team.run("fulfillment", state, plan, order)
            return {"team": {**state["team"], "fulfillment": report}}
        return {}

    def _synthesize(self, state):
        if state.get("strategy") == "multi" and state.get("team", {}).get("fulfillment"):
            plan = Plan.model_validate(state["plan"])
            order = self.store.order(state["customer_id"], plan.order_id)
            return {"synthesis": self.team.run("synthesis", state, plan, order)}
        return {}

    def _review(self, state):
        plan = Plan.model_validate(state["plan"])
        order = self.store.order(state["customer_id"], plan.order_id) if plan.order_id else None
        review = team_gate(state, order, assess(plan, order))
        if review["kind"] == "needs_input" and state.get("clarifications", 0) >= 3:
            review = {
                "kind": "handoff",
                "message": "多次澄清后仍无法形成明确方案，请转人工处理。",
                "policies": [],
            }
        self.store.event(state["run_id"], "业务规则", "validation", "校验订单与售后规则", review)
        result: dict[str, Any] = {
            "assessment": review,
            "response": review["message"],
            "status": review["kind"],
        }
        if review["kind"] == "eligible":
            result.update(
                status="awaiting_approval",
                approval_token=secrets.token_urlsafe(24),
                order_version=order["version"],
            )
        return result

    def _clarify(self, state):
        answer = interrupt({"kind": "clarification", "question": state["response"]})
        return {
            "messages": (state["messages"] + [answer["message"]])[-5:],
            "clarifications": state.get("clarifications", 0) + 1,
        }

    def _approval(self, state):
        answer = interrupt(
            {
                "kind": "approval",
                "plan": state["plan"],
                "assessment": state["assessment"],
                "approval_token": state["approval_token"],
            }
        )
        approved = answer.get("approved") is True
        self.store.event(
            state["run_id"],
            "用户",
            "approval",
            "确认执行" if approved else "撤回申请",
            "确认只授权当前展示的方案。",
        )
        return {
            "approved": approved,
            "status": "running" if approved else "cancelled",
            "response": "你已撤回申请，订单未变更。" if not approved else "正在执行。",
        }

    def _execute(self, state):
        plan = Plan.model_validate(state["plan"])
        try:
            receipt, reused = commit_operation(
                self.store, state["customer_id"], state["run_id"], plan, state["order_version"]
            )
        except StalePlan as exc:
            self.store.event(state["run_id"], "业务规则", "stale", "确认方案已失效", str(exc))
            return {"status": "stale", "response": str(exc)}
        self.store.event(
            state["run_id"],
            "业务服务",
            "dedupe" if reused else "commit",
            "复用既有回执，未重复写入" if reused else "原子提交售后与订单变更",
            receipt,
        )
        if state.get("simulate_timeout") and self.store.claim_fault(state["run_id"]):
            self.store.event(
                state["run_id"],
                "故障注入",
                "fault",
                "模拟提交成功后的响应超时",
                "业务记录已提交；图执行尚未确认成功。点击恢复，验证相同回执被复用。",
            )
            raise ModelFailure("模拟响应超时：售后记录已落库，等待从检查点恢复。")
        verified = self.store.receipt(state["run_id"])
        if not verified or verified["id"] != receipt["id"]:
            raise RuntimeError("业务回执核验失败")
        self.store.event(
            state["run_id"],
            "Harness",
            "verify",
            "回读核验通过",
            {"receipt": verified["id"], "operation_count_for_run": 1},
        )
        return {
            "receipt": verified,
            "status": "completed",
            "response": f"演示售后处理完成，回执 {verified['id']}。金额 ¥{verified['amount_cents'] / 100:.2f}；未接入真实支付或物流。",
        }

    def _drive(self, run_id, value):
        try:
            self.graph.invoke(value, self.config(run_id))
            snapshot = self.graph.get_state(self.config(run_id))
            self.store.update_run(run_id, snapshot.values.get("status", "running"))
        except Exception as exc:
            message = (
                str(exc)
                if isinstance(exc, ModelFailure)
                else "执行遇到异常，可尝试从检查点恢复；详情请检查本地服务日志。"
            )
            self.store.event(run_id, "Harness", "error", "执行暂停，可恢复", message)
            self.store.update_run(run_id, "retryable", message)
        return self.view(run_id)

    def start(self, customer, request):
        with self.lock:
            run_id = self.store.create_run(customer, request, self.settings.mode)
            self.store.event(run_id, "用户", "request", "收到售后诉求", request.message)
            return self._drive(
                run_id,
                {
                    "run_id": run_id,
                    "customer_id": customer,
                    "messages": [request.message],
                    "selected_order": request.order_id,
                    "strategy": request.strategy,
                    "simulate_timeout": request.simulate_timeout,
                    "clarifications": 0,
                },
            )

    def view(self, run_id, customer=None):
        with self.lock:
            row = self.store.run(run_id, customer)
            if not row:
                raise KeyError("任务不存在")
            snapshot = self.graph.get_state(self.config(run_id))
            state = snapshot.values or {}
            read_only = row["strategy"] not in ("single", "multi")
            events = self.store.events(run_id)
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            for event in events:
                if event["kind"] == "usage":
                    data = json.loads(event["detail"])
                    for key in usage:
                        usage[key] += data.get(key, 0) or 0
            return {
                **row,
                "read_only": read_only,
                "plan": state.get("plan"),
                "assessment": state.get("assessment"),
                "team": state.get("team", {}),
                "synthesis": state.get("synthesis", {}),
                "call_limit": self.settings.team_max_calls
                if row["strategy"] == "multi"
                else self.settings.max_calls,
                "response": row["error"] or state.get("response", ""),
                "approval_token": state.get("approval_token")
                if row["status"] == "awaiting_approval" and not read_only
                else None,
                "receipt": self.store.receipt(run_id),
                "events": events,
                "usage": usage,
                "model_calls": sum(e["kind"] == "model" for e in events),
                "recoverable": bool(snapshot.next),
                "next_nodes": list(snapshot.next),
            }

    def resume(self, customer, run_id, request):
        with self.lock:
            view = self.view(run_id, customer)
            if view["read_only"]:
                raise ValueError("此任务仅供查看，请新建申请使用当前处理方式。")
            if view["status"] == "completed":
                return view
            if view["status"] == "awaiting_approval":
                if (
                    request.approve is None
                    or not request.approval_token
                    or not secrets.compare_digest(request.approval_token, view["approval_token"])
                ):
                    raise ValueError("请使用当前方案的确认按钮；确认凭据缺失或已失效。")
                value = {"approved": request.approve}
            elif view["status"] == "needs_input":
                if view["mode"] != self.settings.mode:
                    raise ValueError("此任务创建于其他运行模式，请新建申请，以免切换模式后沿用旧上下文。")
                if not request.message or not request.message.strip():
                    raise ValueError("请补充问题所需的信息。")
                self.store.event(run_id, "用户", "clarification", "补充信息", request.message)
                value = {"message": request.message.strip()}
            else:
                raise ValueError("当前任务不在等待用户输入状态。")
            return self._drive(run_id, Command(resume=value))

    def retry(self, customer, run_id):
        with self.lock:
            view = self.view(run_id, customer)
            if view["read_only"]:
                raise ValueError("此任务仅供查看，请新建申请使用当前处理方式。")
            if view["mode"] != self.settings.mode:
                raise ValueError("此任务创建于其他运行模式，请在当前模式中新建申请。")
            if view["status"] != "retryable" or not view["recoverable"]:
                raise ValueError("当前任务无需恢复。")
            self.store.event(run_id, "用户", "resume", "从持久化检查点恢复", "使用原任务编号和原操作去重键。")
            return self._drive(run_id, None)
