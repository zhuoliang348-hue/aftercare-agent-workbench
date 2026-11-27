import json
import re
import time
from urllib.parse import urlparse

import httpx

from .models import Plan
from .policies import get_policy, search_policies
from .prompts import COORDINATOR_PROMPT, PROMPT_VERSION


class ModelFailure(Exception):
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
    tool("search_policies", "按问题检索虚构商店售后规则", {"query": {"type": "string"}}, ["query"]),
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
        elif name == "search_policies":
            value = search_policies(str(args.get("query", "")))
        elif name == "get_policy":
            value = get_policy(str(args.get("policy_id", ""))) or {"error": "规则不存在"}
        else:
            value = {"error": "工具不在只读白名单中"}
        self.event(state, actor, "tool", name, {"arguments": args, "result": value})
        return value

    def ask(self, state, actor, messages, tools):
        calls = sum(e["kind"] == "model" for e in self.store.events(state["run_id"]))
        limit = self.settings.team_max_calls if state.get("strategy") == "multi" else self.settings.max_calls
        if calls >= limit:
            raise ModelFailure("已达到本任务的模型调用上限，请缩小问题范围或转人工。")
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
            payload = {
                "model": self.settings.model,
                "messages": messages,
                "tools": tools,
                "tool_choice": "auto",
                token_limit: self.settings.max_output_tokens,
            }
            if (
                urlparse(self.settings.base_url).hostname == "api.deepseek.com"
                and self.settings.thinking != "auto"
            ):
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
                if urlparse(self.settings.base_url).hostname == "api.deepseek.com"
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
        context = None
        observed_orders = set()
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
        for _ in range(self.settings.max_calls):
            answer = self.ask(state, "协调 Agent", messages, READ_TOOLS + [final_tool])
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
                        if (
                            candidate.action not in ("handoff", "clarify")
                            and candidate.order_id
                            and candidate.order_id not in prior_observations
                        ):
                            raise ValueError("请先读取目标订单，观察工具结果后再提交计划。")
                        final = candidate
                        value = {"accepted": True}
                    else:
                        value = self.read_tool(fn.get("name"), args, state, "协调 Agent")
                        if fn.get("name") == "get_order":
                            observed_orders.add(str(args.get("order_id", "")))
                        elif fn.get("name") == "list_orders" and isinstance(value, list):
                            observed_orders.update(o["id"] for o in value)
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
        order_matches = re.findall(r"\bO\d{4,}\b", text, re.I)
        order_id = order_matches[-1].upper() if order_matches else state.get("selected_order")
        if "人工" in latest or "不办了" in latest:
            action = "handoff"
        elif (
            re.search(r"取消(?:这笔|这张|该|当前)?(?:待发货)?订单|整单取消", text) or "cancel" in text.lower()
        ):
            action = "cancel"
        elif "换货" in text or "换一" in text or "exchange" in text.lower():
            action = "exchange"
        elif any(w in text for w in ["退货", "退掉", "退一", "退款", "退两"]) or "return" in text.lower():
            action = "return"
        else:
            action = "inquire"
        reason = "unknown"
        if any(w in text for w in ["不喜欢", "买错", "无理由", "不想要", "尺寸不合适", "change_mind"]):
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
            item_id=item_id,
            quantity=quantity,
            reason=reason,
            summary="免费规则演示；自然语言理解能力有限",
        )

    def plan(self, state):
        return self.llm_plan(state) if self.settings.mode == "llm" else self.demo_plan(state)
