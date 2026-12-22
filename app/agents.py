import json
import re
import time
from urllib.parse import urlparse

import httpx

from .models import Plan
from .policies import get_policy, search_policies
from .prompts import COORDINATOR_PROMPT, PROMPT_VERSION
from .routing import asks_about_order, policy_question, write_intent
from .strategies import call_limit


class ModelFailure(Exception):
    pass


class ModelBudgetExhausted(ModelFailure):
    pass


def tool(name, description, properties, required=()):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required),
                "additionalProperties": False,
            },
        },
    }


READ_TOOLS = [
    tool("list_orders", "列出当前客户自己的订单", {}),
    tool(
        "get_order", "查询当前客户指定订单的状态、商品、数量", {"order_id": {"type": "string"}}, ["order_id"]
    ),
    tool("search_policies", "按问题检索售后执行规则与官方法规依据", {"query": {"type": "string"}}, ["query"]),
    tool("get_policy", "读取一条具体规则", {"policy_id": {"type": "string"}}, ["policy_id"]),
]


class Agents:
    def __init__(self, store, settings, client=None, call_guard=None):
        self.store = store
        self.settings = settings
        self.client = client or httpx.Client(timeout=settings.timeout)
        self.call_guard = call_guard

    def event(self, state, actor, kind, title, detail=""):
        self.store.event(state["run_id"], actor, kind, title, detail)

    def read_tool(self, name, args, state, actor):
        if name == "list_orders":
            value = self.store.orders(state["customer_id"])
        elif name == "get_order":
            value = self.store.order(state["customer_id"], str(args.get("order_id", "")))
            value = value or {"error": "当前客户未找到该订单"}
            proposal = state.get("plan") or {}
            if (
                value.get("settlement")
                and proposal.get("item_id")
                and proposal.get("order_id") == value.get("id")
            ):
                from .settlement import quote

                try:
                    value["refund_quote"] = quote(value, proposal["item_id"], proposal["quantity"])
                except ValueError as exc:
                    value["refund_quote"] = {"error": str(exc)}
        elif name == "search_policies":
            value = search_policies(str(args.get("query", "")))
        elif name == "get_policy":
            value = get_policy(str(args.get("policy_id", ""))) or {"error": "规则不存在"}
        else:
            value = {"error": "工具不在只读白名单中"}
        self.event(state, actor, "tool", name, {"arguments": args, "result": value})
        return value

    def ask(self, state, actor, messages, tools):
        calls = sum(
            e["kind"] == "model" for e in self.store.events(state["run_id"], state.get("revision", 1))
        )
        limit = call_limit(self.settings, state.get("strategy", "single"))
        if calls >= limit:
            raise ModelBudgetExhausted("已达到当前版本的模型调用上限，请转人工处理或新建申请。")
        if not self.settings.api_key or not self.settings.model:
            raise ModelFailure("模型模式尚未配置 LLM_API_KEY 和 LLM_MODEL。请配置 .env 后重新启动。")
        if self.call_guard:
            self.call_guard()
        # Reserve budget before the network call, so failed calls count too.
        self.event(state, actor, "model", "请求模型", {"model": self.settings.model, "call": calls + 1})
        started = time.perf_counter()
        try:
            token_limit = (
                "max_completion_tokens" if "api.openai.com" in self.settings.base_url else "max_tokens"
            )
            deepseek = urlparse(self.settings.base_url).hostname == "api.deepseek.com"
            tool_choice = "auto"
            if len(tools) == 1 and (not deepseek or self.settings.thinking == "disabled"):
                tool_choice = {"type": "function", "function": {"name": tools[0]["function"]["name"]}}
            payload = {
                "model": self.settings.model,
                "messages": messages,
                "tools": tools,
                "tool_choice": tool_choice,
                token_limit: self.settings.max_output_tokens,
            }
            if deepseek and self.settings.thinking != "auto":
                payload["thinking"] = {"type": self.settings.thinking}
            response = self.client.post(
                self.settings.base_url + "/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.api_key}"},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
            choice = data["choices"][0]
            answer = choice["message"]
            if not isinstance(answer, dict) or answer.get("role") != "assistant":
                raise ValueError("invalid assistant message")
            if data.get("usage"):
                self.event(state, actor, "usage", "模型用量", data["usage"])
            self.event(
                state,
                actor,
                "model_result",
                "收到模型响应",
                {
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "finish_reason": choice.get("finish_reason"),
                    "tool_names": [c.get("function", {}).get("name") for c in answer.get("tool_calls") or []],
                },
            )
            if choice.get("finish_reason") == "length":
                raise ModelFailure("模型输出达到 token 上限，请提高 LLM_MAX_OUTPUT_TOKENS 或关闭思考模式。")
            # Keep provider-required reasoning only in this in-memory tool dialogue, never in events/checkpoints.
            keys = (
                ("role", "content", "tool_calls", "reasoning_content")
                if deepseek
                else ("role", "content", "tool_calls")
            )
            return {k: answer[k] for k in keys if k in answer}
        except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError) as exc:
            # Never include provider response bodies, Authorization headers, or secrets in API errors.
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            label = {401: "鉴权失败", 403: "访问被拒绝", 404: "接口或模型不存在", 429: "触发限流"}.get(
                status, "请求失败"
            )
            self.event(
                state,
                actor,
                "model_error",
                "模型请求未完成",
                {
                    "type": type(exc).__name__,
                    "http_status": status,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            raise ModelFailure(
                f"模型{label}（{'HTTP ' + str(status) if status else type(exc).__name__}），请检查配置或稍后重试。"
            ) from exc

    def llm_plan(self, state):
        latest = state["messages"][-1]
        context = None
        observed_orders = set()
        observed_policy = False
        previous = state.get("plan")
        if previous and state.get("clarifications", 0):
            order_id = previous.get("order_id") or state.get("selected_order")
            current_order = (
                self.read_tool("get_order", {"order_id": order_id}, state, "上下文恢复") if order_id else None
            )
            if order_id:
                observed_orders.add(order_id)
            policies = []
            for policy in state.get("assessment", {}).get("policies", []):
                value = self.read_tool("get_policy", {"policy_id": policy["id"]}, state, "上下文恢复")
                if "id" in value:
                    policies.append(value)
            observed_policy = bool(policies)
            context = {
                "previous_plan": previous,
                "pending_question": state.get("response"),
                "current_order": current_order,
                "policies": policies,
            }
            self.event(
                state,
                "Harness",
                "context",
                "恢复澄清上下文",
                {
                    "order_id": order_id,
                    "policy_ids": [p["id"] for p in policies],
                    "clarifications": state["clarifications"],
                },
            )
        final_tool = {
            "type": "function",
            "function": {
                "name": "submit_plan",
                "description": "提交结构化售后计划，不能直接写订单。信息不足时保留空编号或 unknown 原因，系统会向用户澄清。",
                "parameters": Plan.model_json_schema(),
            },
        }
        messages = [
            {
                "role": "system",
                "content": COORDINATOR_PROMPT,
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "selected_order": state.get("selected_order"),
                        "messages": state["messages"],
                        "clarification_context": context,
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        self.event(state, "协调 Agent", "prompt", "使用理解提示词", {"version": PROMPT_VERSION})
        for turn in range(self.settings.max_calls):
            has_evidence = observed_policy or bool(observed_orders)
            submit_only = turn == self.settings.max_calls - 1 and has_evidence
            if submit_only:
                messages.append({
                    "role": "user",
                    "content": "已取得核查依据，请直接使用submit_plan提交计划。信息不足时保留空字段或unknown。",
                })
            tools = [final_tool] if submit_only else READ_TOOLS + [final_tool]
            answer = self.ask(state, "协调 Agent", messages, tools)
            messages.append(answer)
            calls = answer.get("tool_calls") or []
            if not calls:
                messages.append(
                    {"role": "user", "content": "请使用 submit_plan 工具提交计划；信息不足可保留空字段。"}
                )
                continue
            if len(calls) > 8:
                raise ModelFailure("模型一次请求的工具过多，已停止。")
            final = None
            prior_observations = set(observed_orders)
            for call in calls:
                fn = call.get("function", {})
                try:
                    args = json.loads(fn.get("arguments", "{}"))
                    if not isinstance(args, dict):
                        raise ValueError("工具参数必须是对象")
                    if fn.get("name") == "submit_plan":
                        candidate = Plan.model_validate(args)
                        if policy_question(latest) or (
                            candidate.action == "inquire"
                            and candidate.inquiry_scope == "policy"
                            and not asks_about_order(latest)
                            and not write_intent(latest)
                        ):
                            candidate = Plan(action="inquire", inquiry_scope="policy", summary="咨询通用售后规则")
                        elif candidate.action == "inquire" and (
                            asks_about_order(latest) or candidate.inquiry_scope == "policy"
                        ):
                            candidate = candidate.model_copy(update={"inquiry_scope": "order"})
                        if (
                            candidate.action not in ("handoff", "clarify")
                            and candidate.order_id
                            and candidate.order_id not in prior_observations
                        ):
                            raise ValueError("请先读取目标订单，观察工具结果后再提交计划。")
                        final = candidate
                        value = {"accepted": True}
                    elif submit_only:
                        raise ValueError("当前轮次只允许调用submit_plan")
                    else:
                        name = fn.get("name")
                        value = self.read_tool(name, args, state, "协调 Agent")
                        if name == "get_order" and args.get("order_id"):
                            observed_orders.add(str(args["order_id"]))
                        elif name == "list_orders" and isinstance(value, list):
                            observed_orders.update(o["id"] for o in value)
                        elif (name == "search_policies" and value) or (name == "get_policy" and "id" in value):
                            observed_policy = True
                except (ValueError, TypeError) as exc:
                    value = {"error": str(exc)[:500]}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(value, ensure_ascii=False)[:7000],
                    }
                )
            if final:
                return final
        raise ModelFailure("模型未能在预算内形成有效计划。")

    def demo_plan(self, state):
        text = "\n".join(state["messages"])
        latest = state["messages"][-1]
        if policy_question(latest):
            return Plan(action="inquire", inquiry_scope="policy", summary="咨询通用售后规则")
        order_matches = re.findall(r"(?<![A-Za-z0-9])O\d{4,}(?![A-Za-z0-9])", text, re.I)
        order_id = order_matches[-1].upper() if order_matches else state.get("selected_order")
        if "人工" in latest or "不办了" in latest:
            action = "handoff"
        elif asks_about_order(latest) and not write_intent(latest) and re.search(
            r"状态|进度|签收|到哪|是否发货|发货了吗|物流|查.*订单", latest
        ):
            action = "inquire"
        elif (
            re.search(r"取消(?:这笔|这张|该|当前)?(?:待发货)?订单|整单取消", text)
            or "cancel" in text.lower()
            or ("取消" in text and write_intent(text))
        ):
            action = "cancel"
        elif "换货" in text or "换一" in text or "exchange" in text.lower():
            action = "exchange"
        elif any(w in text for w in ["退货", "退掉", "退一", "退款", "退两", "申请退"]) or "return" in text.lower():
            action = "return"
        else:
            action = "inquire"
        reason = "unknown"
        if any(w in text for w in ["不喜欢", "买错", "买多了", "个人原因", "无理由", "不想要", "尺寸不合适", "change_mind"]):
            reason = "change_mind"
        if any(w in text for w in ["坏", "故障", "质量", "损坏", "无法使用", "quality"]):
            reason = "quality"
        order = self.read_tool("get_order", {"order_id": order_id}, state, "演示协调器") if order_id else None
        item_id = None
        explicit_items = re.findall(r"\bI\d{4,}\b", text, re.I)
        if explicit_items:
            item_id = explicit_items[-1].upper()
        elif order and "items" in order:
            matched = [
                i
                for i in order["items"]
                if i["name"] in text
                or ("键盘" in text and "键盘" in i["name"])
                or ("数据线" in text and "数据线" in i["name"])
                or ("耳机" in text and "耳机" in i["name"])
            ]
            if len(matched) == 1:
                item_id = matched[0]["id"]
            elif len(order["items"]) == 1:
                item_id = order["items"][0]["id"]
        quantities = re.findall(r"(?:退|换|数量\s*[:：]?)\s*(-?\d+)\s*(?:件|条|个)?", text)
        quantity = (
            int(quantities[-1])
            if quantities
            else (2 if any(w in text for w in ["退两", "换两", "退二"]) else 1)
        )
        # A bounded grammar, not a pretend LLM. Ambiguous/unrecognized requests go to clarification.
        if action in ("return", "exchange") and order and "items" in order:
            if any(w in latest for w in ["全部商品", "所有商品", "键盘和数据线", "键盘、数据线"]):
                item_id = None
        if quantity < 1 or quantity > 99:
            raise ModelFailure("数量必须在 1 到 99 之间。")
        return Plan(
            action=action,
            order_id=order_id,
            inquiry_scope="order" if action == "inquire" and (order_id or asks_about_order(latest)) else None,
            item_id=item_id,
            quantity=quantity,
            reason=reason,
            summary="免费规则演示；自然语言理解能力有限",
        )

    def plan(self, state):
        return self.llm_plan(state) if self.settings.mode == "llm" else self.demo_plan(state)
