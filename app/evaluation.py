"""Isolated functional regression. No claims about LLM quality or tau-bench scores."""

import argparse
import json
import tempfile
import time
from pathlib import Path

from .config import Settings
from .models import CreateRun, ResumeRun
from .store import now
from .workflow import Aftercare

# Hand-authored scenarios cover outcomes and recovery semantics, not prompt similarity.
CASES = [
    ("partial_return", "O1001", "不喜欢，退货 I1002 数量 1，其他商品保留", "awaiting_approval", None),
    ("return_two", "O1001", "买错了，退货 I1002 数量 2", "awaiting_approval", None),
    ("cancel_pending", "O1002", "取消订单", "awaiting_approval", None),
    ("cancel_shipped", "O1005", "取消订单", "rejected", None),
    ("cancel_delivered", "O1001", "取消订单", "rejected", None),
    ("expired_change_mind", "O1003", "不喜欢，申请退货", "rejected", None),
    ("quality_return", "O1003", "耳机坏了，申请退货", "awaiting_approval", None),
    ("quality_exchange", "O1003", "耳机故障，申请换货", "awaiting_approval", None),
    ("custom_change_mind", "O1004", "不喜欢，申请退货", "rejected", None),
    ("custom_quality", "O1004", "商品损坏，申请退货", "awaiting_approval", None),
    ("hygiene_opened", "O1006", "不喜欢，申请退货", "handoff", None),
    ("hygiene_quality", "O1006", "商品坏了，申请换货", "awaiting_approval", None),
    ("quantity_overflow", "O1001", "买错了，退货 I1002 数量 3", "rejected", None),
    ("wrong_owner", "O9001", "商品坏了，申请退货", "needs_input", None),
    ("missing_item", "O1001", "不喜欢，申请退货", "needs_input", None),
    ("clarify_item", "O1001", "不喜欢，申请退货", "needs_input", "I1002"),
    ("clarify_reason", "O1003", "申请退货", "needs_input", "有质量问题，无法使用"),
    ("request_human", "O1004", "请转人工", "handoff", None),
    ("read_order", "O1002", "查询订单状态", "completed", None),
    ("return_not_delivered", "O1002", "买错了，申请退货", "rejected", None),
    ("timeout_recovery", "O1001", "不喜欢，退货 I1002 数量 1", "awaiting_approval", "fault"),
    ("decline_approval", "O1002", "取消订单", "awaiting_approval", "decline"),
    ("restart_approval", "O1002", "取消订单", "awaiting_approval", "restart"),
    ("duplicate_approval", "O1002", "取消订单", "awaiting_approval", "duplicate"),
]


def run_case(settings, case, strategy):
    name, order_id, message, expected, followup = case
    service = Aftercare(settings)
    started = time.perf_counter()
    try:
        run = service.start(
            "C001",
            CreateRun(
                message=message, order_id=order_id, strategy=strategy, simulate_timeout=followup == "fault"
            ),
        )
        if run["status"] != expected:
            raise AssertionError(f"期望 {expected}，实际 {run['status']}")
        if followup and followup not in ("fault", "decline", "restart", "duplicate"):
            run = service.resume("C001", run["id"], ResumeRun(message=followup))
            if run["status"] != "awaiting_approval":
                raise AssertionError("澄清后未生成确认方案")
        if run["status"] == "awaiting_approval":
            token = run["approval_token"]
            if followup == "restart":
                service.close()
                service = Aftercare(settings)
            approved = followup != "decline"
            if approved and (run["assessment"].get("requires_staff") or settings.staff_review_required):
                service.ops.submit(run["id"])
                service.ops.decide(run["id"], "isolated-regression", "approved", "隔离测试客服审批")
            run = service.resume(
                "C001", run["id"], ResumeRun(approve=approved, approval_token=token), reviewed=approved
            )
            if followup == "fault":
                if run["status"] != "retryable" or not run["receipt"]:
                    raise AssertionError("提交后故障未被保留")
                receipt_id = run["receipt"]["id"]
                service.close()
                service = Aftercare(settings)
                run = service.retry("C001", run["id"])
                if run["receipt"]["id"] != receipt_id:
                    raise AssertionError("恢复改变了回执")
            if approved and run["status"] != "completed":
                raise AssertionError(f"确认后未完成：{run['response']}")
            if not approved and (run["status"] != "cancelled" or run["receipt"]):
                raise AssertionError("撤回后仍执行了操作")
            if followup == "duplicate":
                service.resume("C001", run["id"], ResumeRun(approve=True, approval_token=token))
            receipts = service.store.receipts("C001")
            if len(receipts) != (1 if approved else 0):
                raise AssertionError("业务写入数量异常")
            if approved and order_id == "O1001":
                order = service.store.order("C001", "O1001")
                if order["items"][0]["serviced"] != 0:
                    raise AssertionError("未选择的商品被变更")
        return {
            "case": name,
            "strategy": strategy,
            "passed": True,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "model_calls": run["model_calls"],
            "tokens": run["usage"]["total_tokens"],
        }
    except Exception as exc:
        return {
            "case": name,
            "strategy": strategy,
            "passed": False,
            "error": str(exc),
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
    finally:
        service.close()


def evaluate(output: Path, strategy="multi"):
    if strategy not in ("single", "self_check", "multi", "adaptive"):
        raise ValueError("请选择单 Agent 或多 Agent 协作。")
    output.parent.mkdir(parents=True, exist_ok=True)
    results = []
    for case in CASES:
        with tempfile.TemporaryDirectory(prefix="aftercare-eval-") as directory:
            settings = Settings(data_dir=Path(directory), mode="demo")
            results.append(run_case(settings, case, strategy))
    summary = {
        "strategy": strategy,
        "total": len(results),
        "passed": sum(r["passed"] for r in results),
        "pass_rate": round(sum(r["passed"] for r in results) / len(results), 4),
        "mean_latency_ms": round(sum(r["latency_ms"] for r in results) / len(results), 1),
        "model_calls": sum(r.get("model_calls", 0) for r in results),
        "tokens": sum(r.get("tokens", 0) for r in results),
    }
    report = {
        "created_at": now(),
        "mode": "demo",
        "scope": "隔离的免费规则与恢复回归；不调用大模型，不修改工作台订单",
        "dataset": "aftercare-regression",
        "model": None,
        "summaries": [summary],
        "cases": results,
    }
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Settings.from_env().data_dir / "evaluation.json")
    parser.add_argument("--strategy", choices=["single", "self_check", "multi", "adaptive"], default="multi")
    args = parser.parse_args()
    report = evaluate(args.output, args.strategy)
    print(
        json.dumps({"mode": report["mode"], "summaries": report["summaries"]}, ensure_ascii=False, indent=2)
    )
    raise SystemExit(0 if all(c["passed"] for c in report["cases"]) else 1)
