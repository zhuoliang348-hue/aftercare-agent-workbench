"""Public retail plan-extraction adapter. Not the official tau2 interactive benchmark."""

import argparse
import hashlib
import json
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .agents import Agents
from .config import Settings
from .model_evaluation import CallBudget, write_json
from .prompts import PROMPT_VERSION
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "datasets" / "tau2-retail"
router = APIRouter()
JOB_LOCK = threading.Lock()


def assets():
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    for item in manifest["files"]:
        if hashlib.sha256((DATA / item["name"]).read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("Public dataset checksum mismatch")
    return manifest, json.loads((DATA / "tasks.json").read_text(encoding="utf-8"))


@router.get("/api/datasets/catalog")
def catalog():
    manifest, tasks = assets()
    return {
        "source": manifest,
        "tasks": len(tasks),
        "language": "en",
        "split": {"development": 6, "heldout": len(tasks) - 6},
        "supported_plan_subset": ["48", "51", "53"],
        "scope": "公开数据只读计划抽取适配；已知订单上下文、简化数量，非官方τ²成绩，非中国真实工单。",
    }


def evaluate_public(output, max_calls=20, client=None, settings=None):
    manifest, tasks = assets()
    database = json.loads((DATA / "db.json").read_text(encoding="utf-8"))
    budget = CallBudget(max_calls)
    config = settings or Settings.from_env()
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "prompt_version": PROMPT_VERSION,
        "dataset": "tau2-retail-plan-adapter",
        "source_commit": manifest["commit"],
        "mode": "llm",
        "scope": catalog()["scope"],
        "normalization": "提供来自任务标注的已知订单上下文；状态归一为已签收、数量按单件归一；只判定return动作和商品，不执行业务。",
        "source_tasks": len(tasks),
        "heldout_ids": ["48", "51", "53"],
        "max_calls": max_calls,
        "cases": [],
        "model": config.model,
    }
    for task in [task for task in tasks if task["id"] in report["heldout_ids"]]:
        if budget.used >= max_calls:
            break
        action = next(
            a for a in task["evaluation_criteria"]["actions"] if a["name"] == "return_delivered_order_items"
        )
        expected = action["arguments"]
        source_order = database["orders"][expected["order_id"]]
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="public-retail-plan-") as directory:
            settings = replace(config, mode="llm", data_dir=Path(directory), max_calls=6)
            store = Store(settings.data_dir)
            with store.connect() as db:
                db.execute("DELETE FROM items")
                db.execute("DELETE FROM orders")
                db.execute(
                    "INSERT INTO orders VALUES(?,'C001','delivered',?,0)",
                    (source_order["order_id"], (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()),
                )
                for item in source_order["items"]:
                    db.execute(
                        "INSERT INTO items VALUES(?,?,?,?,?,0,0,0)",
                        (
                            item["item_id"],
                            source_order["order_id"],
                            item["name"],
                            round(item["price"] * 100),
                            1,
                        ),
                    )
            run_id = store.create_run(
                "C001", type("Request", (), {"message": "public task", "strategy": "single"})(), "llm"
            )
            agent = Agents(store, settings, client, budget.reserve)
            state = {
                "run_id": run_id,
                "customer_id": "C001",
                "strategy": "single",
                "selected_order": source_order["order_id"],
                "messages": [task["user_scenario"]["instructions"]["reason_for_call"]],
            }
            try:
                plan = agent.plan(state).model_dump()
                checks = {
                    "action": plan["action"] == "return",
                    "order": plan["order_id"] == expected["order_id"],
                    "item": plan["item_id"] == expected["item_ids"][0],
                }
                row = {
                    "source_task_id": task["id"],
                    "plan": plan,
                    "checks": checks,
                    "passed": all(checks.values()),
                }
            except Exception as error:
                row = {"source_task_id": task["id"], "passed": False, "error": str(error)[:300]}
            finally:
                if client is None:
                    agent.client.close()
            events = store.events(run_id)
            row["model_calls"] = sum(e["kind"] == "model" for e in events)
            row["returned_tokens"] = sum(
                json.loads(e["detail"]).get("total_tokens", 0) or 0 for e in events if e["kind"] == "usage"
            )
            row["latency_ms"] = round((time.perf_counter() - started) * 1000)
            report["cases"].append(row)
            write_json(output, report)
            if row.get("error") and row["returned_tokens"] == 0:
                break
    report["summary"] = {
        "run": len(report["cases"]),
        "passed": sum(c["passed"] for c in report["cases"]),
        "calls_reserved": budget.used,
        "returned_tokens": sum(c["returned_tokens"] for c in report["cases"]),
        "semantic_evaluated": sum("plan" in c for c in report["cases"]),
        "supported_cases": 3,
        "semantic_score": (sum(c["passed"] for c in report["cases"]) / len(report["cases"]))
        if report["cases"] and all("plan" in c for c in report["cases"])
        else None,
    }
    report["status"] = (
        "completed"
        if len(report["cases"]) == 3 and all("plan" in c for c in report["cases"])
        else "provider_unavailable"
        if any(c.get("error") and c["returned_tokens"] == 0 for c in report["cases"])
        else "incomplete"
    )
    write_json(output, report)
    return report


class PublicEvaluationRequest(BaseModel):
    max_calls: int = Field(default=10, ge=1, le=20)


@router.get("/api/admin/datasets/report")
def public_report(request: Request):
    user = getattr(request.state, "user", None)
    if not user or user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    path = request.app.state.service.settings.data_dir / "public-evaluation.json"
    return {
        "running": JOB_LOCK.locked(),
        "report": json.loads(path.read_text(encoding="utf-8")) if path.exists() else None,
    }


@router.post("/api/admin/datasets/evaluate", status_code=202)
def run_public(body: PublicEvaluationRequest, request: Request):
    user = getattr(request.state, "user", None)
    if not user or user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    settings = request.app.state.service.settings
    if settings.mode != "llm" or not settings.api_key or not settings.model:
        raise HTTPException(409, "请先配置真实模型")
    if not JOB_LOCK.acquire(blocking=False):
        raise HTTPException(409, "公开评测正在运行")
    output = settings.data_dir / "public-evaluation.json"

    def work():
        try:
            evaluate_public(output, body.max_calls, settings=settings)
        except Exception:
            write_json(output, {"status": "failed", "error": "本地评测执行失败，请查看服务日志"})
        finally:
            JOB_LOCK.release()

    request.app.state.service.ops.audit(
        user["username"], "public_evaluation", "tau2-retail", f"max_calls={body.max_calls}"
    )
    threading.Thread(target=work, daemon=True).start()
    return {
        "running": True,
        "max_calls": body.max_calls,
        "warning": "调用付费模型，最多3个只读适配案例，非官方基准成绩",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "public-retail-model.json")
    parser.add_argument("--max-calls", type=int, default=20, choices=range(1, 21))
    args = parser.parse_args()
    result = evaluate_public(args.output, args.max_calls)
    print(json.dumps(result["summary"], ensure_ascii=False))
