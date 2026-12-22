import json
import secrets
import sqlite3
import threading
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .agents import Agents, ModelBudgetExhausted, ModelFailure
from .commerce import Commerce
from .domain import StalePlan, assess, commit_operation
from .models import Plan
from .operations import Operations
from .risk import execution_status, score_risk
from .routing import is_policy_inquiry, route
from .self_check import check as run_self_check
from .self_check import gate as self_check_gate
from .store import Store, now
from .strategies import STRATEGIES, call_limit
from .team import Team, team_gate

MODEL_NODES = {"plan", "self_check", "policy", "fulfillment", "synthesize"}


class State(TypedDict, total=False):
    revision: int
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
    route_decision: dict
    effective_strategy: str
    self_check: dict


class Aftercare:
    """Single-process graph runner. Durable graph state and atomic business writes are separate."""

    def __init__(self, settings, client=None, call_guard=None):
        self.settings = settings
        self.store = Store(settings.data_dir)
        self.ops = Operations(self.store)
        self.commerce = Commerce(self.store)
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
        graph.add_node("route", self._route)
        graph.add_node("self_check", self._self_check)
        graph.add_node("policy", self._policy)
        graph.add_node("fulfillment", self._fulfillment)
        graph.add_node("synthesize", self._synthesize)
        graph.add_node("review", self._review)
        graph.add_node("clarify", self._clarify)
        graph.add_node("approval", self._approval)
        graph.add_node("execute", self._execute)
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "route")
        graph.add_edge("route", "self_check")
        graph.add_edge("self_check", "policy")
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
        revision = self.store.revision(run_id)
        thread = run_id if revision == 1 else f"{run_id}:v{revision}"
        return {"configurable": {"thread_id": thread}, "recursion_limit": 30}

    def _plan(self, state):
        plan = self.agents.plan(state)
        self.store.event(
            state["run_id"],
            "协调 Agent" if self.settings.mode == "llm" else "演示协调器",
            "plan",
            "形成待核验方案",
            plan.model_dump(),
        )
        return {
            "plan": plan.model_dump(),
            "status": "running",
            "team": {},
            "synthesis": {},
            "self_check": {},
            "route_decision": {},
            "effective_strategy": state["strategy"],
        }

    def _route(self, state):
        if state.get("route_decision"):
            return {}
        plan = Plan.model_validate(state["plan"])
        order = self.store.order(state["customer_id"], plan.order_id) if plan.order_id else None
        decision = (
            route(state, plan, order)
            if state["strategy"] == "adaptive" or is_policy_inquiry(plan, state["messages"][-1])
            else dict(path=state["strategy"], reasons=["用户指定策略"], version="explicit-v1")
        )
        self.store.event(
            state["run_id"],
            "Harness",
            "risk_route",
            "记录实际处理路径",
            dict(requested=state["strategy"], **decision),
        )
        return {"route_decision": decision, "effective_strategy": decision["path"]}

    def _self_check(self, state):
        if state.get("effective_strategy", state["strategy"]) != "self_check":
            return {}
        plan = Plan.model_validate(state["plan"])
        order = self.store.order(state["customer_id"], plan.order_id) if plan.order_id else None
        if (
            not order
            or plan.action in ("clarify", "handoff")
            or (plan.action in ("return", "exchange") and (not plan.item_id or plan.reason == "unknown"))
        ):
            return {}
        return {"self_check": run_self_check(self.agents, state, plan, order)}

    def _policy(self, state):
        plan = Plan.model_validate(state["plan"])
        order = self.store.order(state["customer_id"], plan.order_id) if plan.order_id else None
        if state.get("effective_strategy", state["strategy"]) == "multi":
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
        if state.get("effective_strategy", state.get("strategy")) == "multi" and state.get("team", {}).get(
            "policy"
        ):
            plan = Plan.model_validate(state["plan"])
            order = self.store.order(state["customer_id"], plan.order_id)
            report = self.team.run("fulfillment", state, plan, order)
            return {"team": {**state["team"], "fulfillment": report}}
        return {}

    def _synthesize(self, state):
        if state.get("effective_strategy", state.get("strategy")) == "multi" and state.get("team", {}).get(
            "fulfillment"
        ):
            plan = Plan.model_validate(state["plan"])
            order = self.store.order(state["customer_id"], plan.order_id)
            return {"synthesis": self.team.run("synthesis", state, plan, order)}
        return {}

    def _review(self, state):
        plan = Plan.model_validate(state["plan"])
        order = self.store.order(state["customer_id"], plan.order_id) if plan.order_id else None
        review = team_gate(state, order, assess(plan, order, state["messages"][-1]))
        path = state.get("effective_strategy", state["strategy"])
        if path == "self_check" and order and plan.action not in ("clarify", "handoff"):
            review = self_check_gate(review, state.get("self_check", {}))
        if path == "handoff" or (path == "clarify" and review["kind"] != "needs_input"):
            review = dict(
                kind="handoff" if path == "handoff" else "needs_input",
                message="；".join(state["route_decision"]["reasons"]),
                policies=review.get("policies", []),
            )
        if state.get("revision", 1) > 1 and plan.order_id != state.get("selected_order"):
            review = {
                "kind": "needs_input",
                "message": "修订方案不能更换原申请订单，请核对同一订单的商品与诉求。",
                "policies": [],
            }
        if self.commerce.enabled and review["kind"] == "eligible" and plan.action != "return":
            review = {
                "kind": "handoff",
                "message": "当前Medusa沙箱联动支持退货申请；此动作需要人工办理。",
                "policies": review.get("policies", []),
            }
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
        staff_rejected = answer.get("staff_rejected") is True and not approved
        self.store.event(
            state["run_id"],
            "客服" if staff_rejected else "用户",
            "approval",
            "确认执行" if approved else "客服拒绝申请" if staff_rejected else "撤回申请",
            "确认只授权当前展示的方案。",
        )
        return {
            "approved": approved,
            "status": "running" if approved else "rejected" if staff_rejected else "cancelled",
            "response": "客服已拒绝申请，订单未变更。"
            if staff_rejected
            else "你已撤回申请，订单未变更。"
            if not approved
            else "正在执行。",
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
        external = self.commerce.submit(receipt, self.store.order(state["customer_id"], plan.order_id))
        if external["status"] == "uncertain":
            raise ModelFailure("外部电商系统结果待核实。请恢复原任务查询结果，勿重复创建申请。")
        if external["status"] == "requested":
            self.store.event(state["run_id"], "Medusa", "external_receipt", "外部退货申请已创建", external)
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
            "response": (
                f"退货申请已记录，外部编号 {external.get('backend_id')}。等待寄回与验货，不代表退款到账。"
                if external["status"] == "requested"
                else f"本地模拟申请已记录，回执 {verified['id']}。预计金额 {verified.get('currency', 'CNY')} {verified['amount_cents'] / 100:.2f}；未发生真实退款。"
            ),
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
            title = "当前版本模型调用预算耗尽" if isinstance(exc, ModelBudgetExhausted) else "执行暂停"
            self.store.event(run_id, "Harness", "error", title, message)
            self.store.update_run(run_id, "retryable", message)
        if self.settings.staff_review_required and self.store.run(run_id)["status"] == "handoff":
            self.ops.submit(run_id)
        return self.view(run_id)

    def start(self, customer, request):
        with self.lock:
            if request.order_id and self.store.is_deleted(customer, "orders", request.order_id):
                raise ValueError("订单已从客户列表删除，请先在回收站恢复订单")
            run_id = self.store.create_run(customer, request, self.settings.mode)
            with self.store.connect() as db:
                db.execute("INSERT INTO case_heads VALUES(?,1,?)", (run_id, request.message))
            self.store.event(run_id, "用户", "request", "收到售后诉求", request.message)
            return self._drive(
                run_id,
                {
                    "run_id": run_id,
                    "revision": 1,
                    "customer_id": customer,
                    "messages": [request.message],
                    "selected_order": request.order_id,
                    "strategy": request.strategy,
                    "simulate_timeout": request.simulate_timeout,
                    "clarifications": 0,
                },
            )

    def revise(self, run_id, actor, message, note, expected_revision):
        with self.lock:
            current = self.view(run_id)
            if current["read_only"] or current["mode"] != self.settings.mode:
                raise ValueError("此历史申请属于其他处理方式或运行模式，不能在当前模式修订")
            if current["revision"] != expected_revision:
                raise ValueError("方案版本已更新，请刷新工单后再修订")
            if current["receipt"] or current["status"] in ("completed", "running", "cancelled"):
                raise ValueError("已执行、已撤回或正在处理的申请不能修订；外部结果待核实请恢复原任务")
            if not message.strip():
                raise ValueError("请输入完整修订诉求")
            review = current.get("review") or {}
            if review.get("status") not in ("pending", "claimed") or (
                review.get("assignee") and review["assignee"] != actor
            ):
                raise ValueError("工单已处理或已由其他客服接单")
            archive = {
                key: current.get(key)
                for key in ("plan", "assessment", "team", "status", "response", "message", "currency")
            }
            version = current["revision"] + 1
            prior_state = self.graph.get_state(self.config(run_id)).values
            with self.store.connect() as db:
                simulate_timeout = current["simulate_timeout"] and not db.execute(
                    "SELECT 1 FROM injected_faults WHERE run_id=?", (run_id,)
                ).fetchone()
                db.execute(
                    "INSERT INTO plan_versions VALUES(?,?,?,?,?,?)",
                    (
                        run_id,
                        current["revision"],
                        json.dumps(archive, ensure_ascii=False),
                        actor,
                        note,
                        now(),
                    ),
                )
                db.execute(
                    "INSERT INTO case_heads VALUES(?,?,?) ON CONFLICT(run_id) DO UPDATE SET revision=excluded.revision,message=excluded.message",
                    (run_id, version, message.strip()),
                )
                db.execute(
                    "UPDATE reviews SET status='claimed',assignee=?,note=?,customer_confirmed=0,revision=?,confirmed_revision=0,updated_at=? WHERE run_id=?",
                    (actor, note, version, now(), run_id),
                )
            self.store.update_run(run_id, "running")
            self.store.event(
                run_id,
                actor,
                "revision",
                "客服修订方案，原确认已失效",
                {"revision": version, "message": message.strip(), "note": note},
            )
            self.ops.audit(actor, "revise", run_id, f"v{current['revision']} -> v{version}: {note}")
            return self._drive(
                run_id,
                {
                    "run_id": run_id,
                    "revision": version,
                    "customer_id": current["customer_id"],
                    "messages": [message.strip()],
                    "selected_order": (current.get("plan") or {}).get("order_id") or prior_state.get("selected_order"),
                    "strategy": current["strategy"],
                    "simulate_timeout": simulate_timeout,
                    "clarifications": 0,
                },
            )

    def reject_unexecuted(self, run_id, actor, note, expected_revision):
        with self.lock:
            current = self.view(run_id)
            review = current["review"] or {}
            if current["revision"] != expected_revision or review.get("revision") != expected_revision:
                raise ValueError("方案版本已更新，请刷新工单后再操作")
            if (
                current["status"] not in ("retryable", "handoff")
                or current["receipt"]
                or current["read_only"]
                or current["mode"] != self.settings.mode
                or review.get("status") not in ("pending", "claimed")
                or (review.get("assignee") and review["assignee"] != actor)
            ):
                raise ValueError("仅可拒绝本人负责或未分配且尚未执行的待复核工单")
            with self.store.connect() as db:
                self.ops.decide(run_id, actor, "rejected", note, db=db)
                self.store.update_run(run_id, "rejected", "客服已拒绝申请，订单未变更。", db=db)
                self.store.event(run_id, actor, "approval", "客服拒绝未执行申请", note, db=db)
            return self.view(run_id)

    def view(self, run_id, customer=None):
        with self.lock:
            row = self.store.run(run_id, customer)
            if not row:
                raise KeyError("任务不存在")
            snapshot = self.graph.get_state(self.config(run_id))
            state = snapshot.values or {}
            revision = self.store.revision(run_id)
            with self.store.connect() as db:
                head = db.execute("SELECT message FROM case_heads WHERE run_id=?", (run_id,)).fetchone()
            plan = state.get("plan") or {}
            assessment = state.get("assessment") or {}
            route_decision = state.get("route_decision") or {}
            plan_order = plan.get("order_id")
            order = self.store.order(row["customer_id"], plan_order) if plan_order else None
            read_only = row["strategy"] not in STRATEGIES
            events = self.store.events(run_id)
            revision_events = [e for e in events if e.get("revision", 1) == revision]
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            for event in revision_events:
                if event["kind"] == "usage":
                    data = json.loads(event["detail"])
                    for key in usage:
                        usage[key] += data.get(key, 0) or 0
            review = self.ops.review(run_id)
            receipt = self.store.receipt(run_id)
            model_calls = sum(e["kind"] == "model" for e in revision_events)
            limit = call_limit(self.settings, row["strategy"])
            next_nodes = list(snapshot.next)
            retryable = row["status"] == "retryable"
            budget_exhausted = (
                retryable
                and not receipt
                and model_calls >= limit
                and (not next_nodes or bool(MODEL_NODES.intersection(next_nodes)))
            )
            can_retry = retryable and not read_only and not budget_exhausted and bool(next_nodes or receipt)
            commerce = self.commerce.operation(run_id)
            review_status = (review or {}).get("status")
            execution = execution_status(
                row["status"], review_status, receipt,
                (commerce or {}).get("status", "not_submitted" if self.commerce.enabled else "disabled"),
            )
            affected_items = [
                item for item in (order or {}).get("items", [])
                if item["id"] == plan.get("item_id") or plan.get("action") == "cancel"
            ]
            risk = score_risk(
                status=row["status"], plan=plan, assessment=assessment, route_decision=route_decision,
                policy_exception=any(item["personalized"] or item["hygiene_opened"] for item in affected_items),
                has_settlement=bool((order or {}).get("settlement")),
                review_status=review_status, execution=execution, revision=revision,
            )
            messages = self.store.case_messages(run_id)
            latest_reply = next(
                (msg for msg in reversed(messages) if msg["sender_role"] in ("support", "admin")), None
            )
            can_message = (
                not read_only
                and (not plan_order or order is not None)
                and not (plan.get("action") == "inquire" and row["status"] == "completed")
            )
            return {
                **row,
                "original_message": row["message"],
                "message": head[0] if head else row["message"],
                "revision": revision,
                "versions": self.store.versions(run_id),
                "read_only": read_only,
                "review": review,
                "commerce": commerce,
                "execution": execution,
                **risk,
                "case_messages": messages,
                "message_count": len(messages),
                "latest_staff_reply": latest_reply,
                "can_message": can_message,
                "currency": (order or {}).get("currency", "CNY"),
                "order_source": (order or {}).get("source"),
                "plan": state.get("plan"),
                "assessment": state.get("assessment"),
                "team": state.get("team", {}),
                "synthesis": state.get("synthesis", {}),
                "self_check": state.get("self_check", {}),
                "route_decision": state.get("route_decision", {}),
                "effective_strategy": state.get("effective_strategy", row["strategy"]),
                "call_limit": limit,
                "response": row["error"] or state.get("response", ""),
                "approval_token": state.get("approval_token")
                if row["status"] == "awaiting_approval" and not read_only
                else None,
                "receipt": receipt,
                "events": events,
                "usage": usage,
                "model_calls": model_calls,
                "total_model_calls": sum(e["kind"] == "model" for e in events),
                "recoverable": bool(next_nodes),
                "next_nodes": next_nodes,
                "budget_exhausted": budget_exhausted,
                "can_retry": can_retry,
                "simulate_timeout": bool(state.get("simulate_timeout")),
            }

    def message(self, run_id, sender_role, sender_name, body, customer=None):
        if sender_role == "customer" and not customer:
            raise KeyError("任务不存在")
        with self.lock:
            current = self.view(run_id, customer)
            if not current["can_message"]:
                raise ValueError("此任务仅供查看或没有可访问的关联订单")
            staff = sender_role in ("support", "admin")
            actor, kind, title = ("客服", "staff_reply", "客服回复") if staff else ("用户", "message", "补充留言")
            with self.store.connect() as db:
                message_id = self.store.add_case_message(run_id, sender_role, sender_name, body, db=db)
                stamp = now()
                db.execute("UPDATE runs SET updated_at=? WHERE id=?", (stamp, run_id))
                if staff:
                    db.execute("UPDATE reviews SET updated_at=? WHERE run_id=?", (stamp, run_id))
                self.store.event(run_id, actor, kind, title, body, db=db)
                self.ops.audit(sender_name, kind, run_id, f"message_id={message_id}", db=db)
            return self.view(run_id, customer)

    def validate_resume(self, customer, run_id, request):
        """Read-only preflight shared by customer confirmation and staff decisions."""
        view = self.view(run_id, customer)
        if view["revision"] > 1 and request.revision is None:
            raise ValueError("修订方案需要版本信息，请刷新原申请后再确认或补充")
        if request.revision is not None and request.revision != view["revision"]:
            raise ValueError("方案已修订，旧确认无效。请查看当前版本并重新确认")
        if view["read_only"]:
            raise ValueError("此任务仅供查看，请新建申请使用当前处理方式。")
        if view["status"] == "awaiting_approval":
            if (
                request.approve is None
                or not request.approval_token
                or not view["approval_token"]
                or not secrets.compare_digest(request.approval_token, view["approval_token"])
            ):
                raise ValueError("请使用当前方案的确认按钮；确认凭据缺失或已失效。")
            if "approval" not in view["next_nodes"]:
                raise ValueError("审批检查点不可用，请先核查原任务，不能登记新的审批决定。")
        elif view["status"] not in ("completed", "needs_input"):
            raise ValueError("当前任务不在等待用户输入状态。")
        return view

    def resume(self, customer, run_id, request, reviewed=False):
        with self.lock:
            view = self.validate_resume(customer, run_id, request)
            if view["status"] == "completed":
                return view
            if view["status"] == "awaiting_approval":
                if (
                    request.approve
                    and (
                        self.settings.staff_review_required
                        or view.get("assessment", {}).get("requires_staff")
                    )
                    and not reviewed
                ):
                    self.ops.submit(run_id, confirmed=True)
                    result = self.view(run_id, customer)
                    result["response"] = "已确认申请，等待客服复核，尚未执行业务变更。"
                    return result
                value = {"approved": request.approve, "staff_rejected": reviewed and not request.approve}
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
            if view["status"] != "retryable":
                raise ValueError("当前任务无需恢复。")
            if view["budget_exhausted"]:
                return view
            if not view["recoverable"]:
                if not view["receipt"]:
                    raise ValueError("缺少可恢复检查点及本地回执，请人工核查原任务。")
                receipt = view["receipt"]
                external = self.commerce.submit(receipt, self.store.order(customer, receipt["order_id"]))
                self.store.event(run_id, "Harness", "reconcile", "按原业务键回查已登记回执", external)
                if external["status"] == "uncertain":
                    self.store.update_run(
                        run_id, "retryable", "本地回执已登记，外部结果仍待核实，请恢复原任务继续回查。"
                    )
                else:
                    self.store.update_run(run_id, "completed")
                return self.view(run_id, customer)
            self.store.event(run_id, "用户", "resume", "从持久化检查点恢复", "使用原任务编号和原操作去重键。")
            return self._drive(run_id, None)
