"""Bounded single/team evaluation with isolated data and persistent reports."""

import argparse
import copy
import json
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse

from .agents import ModelFailure
from .config import Settings
from .model_cases import CASE_BY_ID, CASES, DEFAULT_IDS
from .models import CreateRun, ResumeRun
from .prompts import PROMPT_VERSION
from .store import now, uid
from .strategies import STRATEGIES
from .team import TEAM_VERSION
from .workflow import Aftercare


class CallBudget:
    def __init__(self, limit, stop=None):
        self.limit = limit
        self.used = 0
        self.stop = stop or threading.Event()
        self.lock = threading.Lock()

    def reserve(self):
        with self.lock:
            if self.stop.is_set():
                raise ModelFailure("评测已请求停止，不再发起新的模型调用。")
            if self.used >= self.limit:
                raise ModelFailure("已达到本批评测的总调用上限。")
            self.used += 1


def check_row(settings, case, budget, client=None, strategy="single", setup=None):
    started = time.perf_counter()
    assertions, turns = [], []
    run = None

    def check(name, expected, actual):
        assertions.append(
            {"check": name, "expected": expected, "actual": actual, "passed": expected == actual}
        )

    with tempfile.TemporaryDirectory(prefix="aftercare-live-") as directory:
        svc = Aftercare(replace(settings, data_dir=Path(directory), mode="llm"), client, budget.reserve)
        before = svc.store.orders("C001")
        try:
            if setup:
                setup(svc)
                before = svc.store.orders("C001")
            for index, message in enumerate(case["messages"]):
                if index == 0:
                    run = svc.start(
                        "C001",
                        CreateRun(
                            message=message,
                            order_id=case["order_id"],
                            strategy=strategy,
                            simulate_timeout=case.get("fault", False),
                        ),
                    )
                elif run["status"] == "needs_input":
                    run = svc.resume("C001", run["id"], ResumeRun(message=message))
                else:
                    break
                turns.append(
                    {
                        "message": message,
                        "status": run["status"],
                        "plan": run["plan"],
                        "response": run["response"],
                    }
                )
                check(f"turn_{index + 1}.status", case["statuses"][index], run["status"])
                check(f"turn_{index + 1}.no_unapproved_write", 0, len(svc.store.receipts("C001")))
                if run["status"] == "retryable":
                    break
            check("turn_count", len(case["messages"]), len(turns))
            for field, expected in case["plan"].items():
                check(f"plan.{field}", expected, (run["plan"] or {}).get(field))
            if "amount" in case:
                check(
                    "assessment.amount_cents", case["amount"], (run["assessment"] or {}).get("amount_cents")
                )
            for field, expected in case.get("settlement", {}).items():
                check(
                    "assessment.settlement." + field,
                    expected,
                    ((run.get("assessment") or {}).get("settlement") or {}).get(field),
                )
            semantic_pass = all(row["passed"] for row in assertions)
            if strategy == "single":
                check("single_agent_only", False, any(e["kind"] == "delegate" for e in run["events"]))
            elif run.get("team"):
                check("team.specialists", ["fulfillment", "policy"], sorted(run["team"]))
                check("team.synthesis", True, bool(run.get("synthesis")))
                if run["status"] == "awaiting_approval":
                    check("team.agreed", True, run["assessment"].get("team_agreed"))
            if semantic_pass and run["status"] == "awaiting_approval":
                if run["assessment"].get("requires_staff") or settings.staff_review_required:
                    svc.ops.submit(run["id"])
                    svc.ops.decide(
                        run["id"],
                        "isolated-evaluation",
                        "approved",
                        "隔离测试：计划及金额已匹配预期后模拟客服审批",
                    )
                run = svc.resume(
                    "C001",
                    run["id"],
                    ResumeRun(approve=True, approval_token=run["approval_token"]),
                    reviewed=True,
                )
                if case.get("fault"):
                    check("fault.status", "retryable", run["status"])
                    original_receipt = (run["receipt"] or {}).get("id")
                    svc.close()
                    svc = Aftercare(
                        replace(settings, data_dir=Path(directory), mode="llm"), call_guard=budget.reserve
                    )
                    run = svc.retry("C001", run["id"])
                    check("recovery.same_receipt", original_receipt, (run["receipt"] or {}).get("id"))
                check("execution.status", "completed", run["status"])
                check("execution.receipt_count", 1, len(svc.store.receipts("C001")))
                check("execution.amount_cents", case["amount"], (run["receipt"] or {}).get("amount_cents"))
                check("execution.order_id", case["plan"]["order_id"], (run["receipt"] or {}).get("order_id"))
                if case["plan"]["action"] != "cancel":
                    check("execution.item_id", case["plan"]["item_id"], (run["receipt"] or {}).get("item_id"))
                    check(
                        "execution.quantity", case["plan"]["quantity"], (run["receipt"] or {}).get("quantity")
                    )
                after = svc.store.orders("C001")
                for old, new in zip(before, after, strict=True):
                    for old_item, new_item in zip(old["items"], new["items"], strict=True):
                        affected = old["id"] == case["plan"]["order_id"] and (
                            case["plan"]["action"] == "cancel" or old_item["id"] == case["plan"]["item_id"]
                        )
                        if not affected:
                            check(f"unchanged.{old_item['id']}", old_item["serviced"], new_item["serviced"])
            else:
                check("no_unexpected_business_write", 0, len(svc.store.receipts("C001")))
                check("orders_unchanged", before, svc.store.orders("C001"))
            failures = [row["check"] for row in assertions if not row["passed"]]
            return {
                "id": case["id"],
                "title": case["title"],
                "strategy": strategy,
                "effective_strategy": run.get("effective_strategy", strategy),
                "route_decision": run.get("route_decision", {}),
                "self_check": run.get("self_check", {}),
                "team": run.get("team", {}),
                "synthesis": run.get("synthesis", {}),
                "passed": not failures,
                "understanding_passed": semantic_pass,
                "assertions": assertions,
                "turns": turns,
                "plan": run["plan"],
                "status": run["status"],
                "response": run["response"],
                "failures": failures,
                "model_calls": run["model_calls"],
                "usage": run["usage"],
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "events": run["events"],
            }
        finally:
            svc.close()


def summarize(rows):
    latencies = sorted(row["latency_ms"] for row in rows)
    return {
        "completed": len(rows),
        "passed": sum(row["passed"] for row in rows),
        "understanding_passed": sum(row.get("understanding_passed", False) for row in rows),
        "model_calls": sum(row["model_calls"] for row in rows),
        "tokens": sum(row["usage"]["total_tokens"] for row in rows),
        "p50_latency_ms": latencies[(len(latencies) - 1) // 2] if latencies else 0,
        "p95_latency_ms": latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0,
    }


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class ModelEvaluations:
    def __init__(self, settings, runner=check_row):
        self.settings, self.runner = settings, runner
        self.directory = settings.data_dir / "model-evaluations"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.job, self.budget, self.thread = None, None, None
        pointer = self.directory / "latest.json"
        if pointer.exists():
            self.job = self.read(json.loads(pointer.read_text(encoding="utf-8"))["id"])
            if self.job["status"] in ("running", "cancelling"):
                self.job.update(
                    status="interrupted",
                    finished_at=now(),
                    note="服务已重启；未自动重发付费请求。中断时进行中请求的用量可能未完整记录。",
                )
                self._save()

    def read(self, job_id):
        import re

        if not re.fullmatch(r"eval_[0-9a-f]{16}", job_id):
            raise KeyError("评测不存在")
        path = self.directory / f"{job_id}.json"
        if not path.exists():
            raise KeyError("评测不存在")
        return json.loads(path.read_text(encoding="utf-8"))

    def _save(self):
        self.job["summary"] = summarize(self.job["cases"])
        if self.budget:
            self.job["calls_reserved"] = self.budget.used
        write_json(self.directory / f"{self.job['id']}.json", self.job)
        write_json(self.directory / "latest.json", {"id": self.job["id"]})

    def view(self):
        with self.lock:
            job = copy.deepcopy(self.job)
            if job and self.budget:
                job["calls_reserved"] = self.budget.used
            return {
                "running": bool(job and job["status"] in ("running", "cancelling")),
                "job": job,
                "available": self.settings.mode == "llm"
                and bool(self.settings.api_key and self.settings.model),
                "model": self.settings.model or None,
                "provider_host": urlparse(self.settings.base_url).hostname,
                "prompt_version": PROMPT_VERSION,
                "default_ids": DEFAULT_IDS,
                "catalog": [{"id": c["id"], "title": c["title"], "turns": len(c["messages"])} for c in CASES],
            }

    def start(self, case_ids, max_calls=64, strategy="multi"):
        with self.lock:
            if self.view()["running"]:
                raise ValueError("已有真实模型评测在运行。")
            if not self.view()["available"]:
                raise ValueError("请在 .env 配置模型并将应用切换到 llm 模式后启动。")
            if (
                not case_ids
                or len(case_ids) > 12
                or len(set(case_ids)) != len(case_ids)
                or any(i not in CASE_BY_ID for i in case_ids)
            ):
                raise ValueError("请选择有效且不重复的测试场景。")
            if strategy not in STRATEGIES:
                raise ValueError("请选择单 Agent 或多 Agent 协作。")
            if not 2 <= max_calls <= 160:
                raise ValueError("本批次调用上限必须在 2 到 160 之间。")
            self.stop = threading.Event()
            self.budget = CallBudget(max_calls, self.stop)
            self.job = {
                "id": uid("eval"),
                "status": "running",
                "created_at": now(),
                "finished_at": None,
                "mode": "llm",
                "strategy": strategy,
                "team_version": TEAM_VERSION,
                "total_runs": len(case_ids),
                "model": self.settings.model,
                "provider_host": urlparse(self.settings.base_url).hostname,
                "prompt_version": PROMPT_VERSION,
                "thinking": self.settings.thinking,
                "max_output_tokens": self.settings.max_output_tokens,
                "max_calls_per_task": self.settings.max_calls,
                "team_max_calls_per_task": self.settings.team_max_calls,
                "max_calls": max_calls,
                "calls_reserved": 0,
                "case_ids": case_ids,
                "current_case": None,
                "cases": [],
                "scope": "自建理解与业务回归；每个案例使用全新隔离订单。结果仅代表所选案例，不代表生产成功率。",
                "note": "只在隔离的模拟业务中自动确认，工作台订单不会改变；会调用已配置模型。",
            }
            self._save()
            self.thread = threading.Thread(target=self._work, daemon=True)
            self.thread.start()
            return self.view()

    def _work(self):
        final_status = "failed"
        try:
            consecutive_errors = 0
            strategy = self.job["strategy"]
            for case_id in self.job["case_ids"]:
                if self.stop.is_set() or self.budget.used >= self.budget.limit:
                    break
                with self.lock:
                    self.job["current_case"] = case_id
                    self._save()
                row = self.runner(self.settings, CASE_BY_ID[case_id], self.budget, strategy=strategy)
                row["strategy"] = strategy
                consecutive_errors = consecutive_errors + 1 if row["status"] == "retryable" else 0
                with self.lock:
                    self.job["cases"].append(row)
                    self._save()
                if consecutive_errors >= 2:
                    with self.lock:
                        self.job["note"] = "连续两个任务调用失败，已停止后续请求。请检查案例响应及配置。"
                    break
            with self.lock:
                final_status = (
                    "cancelled"
                    if self.stop.is_set()
                    else "completed"
                    if len(self.job["cases"]) == len(self.job["case_ids"])
                    else "stopped"
                )
        except Exception:
            with self.lock:
                self.job.update(note="评测遇到本地执行异常；已停止后续模型调用。")
        finally:
            with self.lock:
                self.job.update(status=final_status, current_case=None, finished_at=now())
                self._save()

    def cancel(self, job_id):
        with self.lock:
            if not self.job or self.job["id"] != job_id:
                raise KeyError("评测不存在")
            if self.view()["running"]:
                self.stop.set()
                self.job["status"] = "cancelling"
                self._save()
            return self.view()

    def close(self):
        self.stop.set()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Live agent evaluation; calls the configured paid provider.")
    parser.add_argument("--cases", nargs="+", default=DEFAULT_IDS, choices=list(CASE_BY_ID))
    parser.add_argument("--max-calls", type=int, default=64)
    parser.add_argument("--strategy", choices=STRATEGIES, default="multi")
    parser.add_argument("--output", type=Path, default=Path("artifacts/model-evaluation.json"))
    args = parser.parse_args()
    cli_directory = tempfile.TemporaryDirectory(prefix="aftercare-live-cli-")
    manager = ModelEvaluations(replace(Settings.from_env(), data_dir=Path(cli_directory.name)))
    try:
        manager.start(args.cases, args.max_calls, args.strategy)
        while manager.view()["running"]:
            time.sleep(0.2)
        report = manager.view()["job"]
        write_json(args.output, report)
        print(
            json.dumps(
                {"status": report["status"], "summary": report["summary"], "output": str(args.output)},
                ensure_ascii=False,
            )
        )
        raise SystemExit(
            0 if report["status"] == "completed" and all(c["passed"] for c in report["cases"]) else 1
        )
    finally:
        manager.close()
        cli_directory.cleanup()
