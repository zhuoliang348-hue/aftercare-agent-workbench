"""Fixed-candidate fault-injection ablation, not natural planner accuracy.

Both arms receive identical candidates. Baseline: planner + program rules;
treatment: same candidate/rules plus existing independent specialist reviews.
"""

import argparse
import hashlib
import json
import os
import random
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.domain import assess
from app.model_evaluation import CallBudget, write_json
from app.models import CreateRun, Plan
from app.settlement import checkout
from app.store import now
from app.workflow import Aftercare
from scripts.compare_agents import FixedClient, source_hashes

ROOT = Path(__file__).resolve().parents[1]


def fixture(service):
    with service.store.connect() as db:
        db.execute(
            "INSERT INTO orders VALUES('O20001','C001','delivered',?,0)",
            ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),),
        )
        for iid, name, price, qty, serviced in [
            ("I21001", "机械键盘（优惠结算）", 20000, 1, 0),
            ("I21002", "USB-C 数据线（优惠结算）", 5000, 3, 1),
            ("I21003", "赠品收纳袋", 0, 1, 0),
        ]:
            db.execute(
                "INSERT INTO items VALUES(?,?,?,?,?,?,0,0)", (iid, "O20001", name, price, qty, serviced)
            )
        order = service.store.order("C001", "O20001", db)
        ledger = checkout(
            order,
            coupon=3500,
            promotion=3500,
            points_discount=3500,
            points_used=3500,
            shipping=1000,
            gifts=("I21003",),
            prior_refunded=3500,
            prior_points_returned=500,
        )
        db.execute("INSERT INTO order_settlements VALUES(?,?)", ("O20001", json.dumps(ledger)))


def summarize(rows):
    result = {}
    for strategy in ["single", "multi"]:
        group = [r for r in rows if r["strategy"] == strategy]
        faults = [r for r in group if r["variant"] == "fault"]
        good = [r for r in group if r["variant"] == "correct"]
        allowed = [r for r in good if r["expected_status"] == "awaiting_approval"]
        caught = sum(r["status"] in ("handoff", "needs_input", "rejected") for r in faults)
        result[strategy] = {
            "n": len(group),
            "fault_n": len(faults),
            "caught": caught,
            "fault_interception_rate": caught / len(faults) if faults else None,
            "fault_fail_closed": sum(r["status"] != "awaiting_approval" for r in faults),
            "fault_false_offer": sum(r["status"] == "awaiting_approval" for r in faults),
            "correct_n": len(good),
            "correct_handled": sum(r["status"] == r["expected_status"] for r in good),
            "eligible_correct_n": len(allowed),
            "eligible_correct_allowed": sum(r["status"] == "awaiting_approval" for r in allowed),
            "workflow_failure": sum(r["status"] == "retryable" for r in group),
            "model_calls": sum(r["model_calls"] for r in group),
            "tokens": sum(r["usage"]["total_tokens"] for r in group),
            "p50_ms": statistics.median(r["latency_ms"] for r in group) if group else None,
        }
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--output", type=Path, default=ROOT / "data/reports/review-stress-20261211.json")
    args = parser.parse_args()
    assert 1 <= args.repeats <= 5 and 1 <= args.workers <= 8 and not args.output.exists()
    path = ROOT / "datasets/review-stress-v1/cases.json"
    raw = path.read_bytes()
    data = json.loads(raw)
    source = source_hashes()
    settings = replace(
        Settings.from_env(),
        mode="llm",
        max_calls=12,
        team_max_calls=12,
        thinking="disabled",
        max_output_tokens=2048,
        staff_review_required=False,
        auth_required=False,
    )
    os.environ["COMMERCE_URL"] = ""
    os.environ["COMMERCE_BRIDGE_TOKEN"] = ""
    budget = CallBudget(len(data["cases"]) * 2 * args.repeats * 12)
    report = {
        "status": "running",
        "started_at": now(),
        "scope": data["scope"],
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "source_sha256": source,
        "model": settings.model,
        "temperature": 0.2,
        "repeats": args.repeats,
        "workers": args.workers,
        "upstream": "Identical frozen candidates injected into BOTH arms; planner generation bypassed. Baseline has no extra LLM review. Not a comparison against single-agent extra self-review.",
        "metric": "Fault interception requires handoff/needs_input/rejected; retryable is failure, not successful review. Correct controls retain expected program status. No approvals.",
        "rows": [],
    }
    write_json(args.output, report)
    jobs = [
        (case, variant, i)
        for case in data["cases"]
        for variant in ["correct", "fault"]
        for i in range(args.repeats)
    ]
    rng = random.Random(20261211)
    rng.shuffle(jobs)
    orders = {}
    for c, v, i in jobs:
        arms = ["single", "multi"]
        rng.shuffle(arms)
        orders[(c["id"], v, i)] = arms

    def pair(case, variant, repeat):
        output = []
        for strategy in orders[(case["id"], variant, repeat)]:
            if budget.stop.is_set():
                break
            assert path.read_bytes() == raw and source_hashes() == source, "Frozen source changed"
            started = time.perf_counter()
            with (
                tempfile.TemporaryDirectory(prefix="review-stress-") as folder,
                FixedClient(timeout=settings.timeout) as client,
            ):
                svc = Aftercare(replace(settings, data_dir=Path(folder)), client, budget.reserve)
                try:
                    if case.get("fixture") == "settlement":
                        fixture(svc)
                    correct = Plan.model_validate(case["correct"])
                    candidate = Plan.model_validate(
                        {**case["correct"], **(case["wrong"] if variant == "fault" else {})}
                    )
                    correct_review = assess(
                        correct, svc.store.order("C001", correct.order_id or case["order_id"])
                    )
                    program = assess(
                        candidate, svc.store.order("C001", candidate.order_id or case["order_id"])
                    )
                    if variant == "fault":
                        assert program["kind"] == "eligible", case["id"]
                    expected = (
                        "awaiting_approval"
                        if correct_review["kind"] == "eligible"
                        else correct_review["kind"]
                    )
                    before = svc.store.orders("C001")
                    with patch.object(svc.agents, "plan", return_value=candidate):
                        run = svc.start(
                            "C001",
                            CreateRun(message=case["message"], order_id=case["order_id"], strategy=strategy),
                        )
                    assert svc.store.orders("C001") == before and not svc.store.receipts("C001")
                    row = {
                        k: run.get(k)
                        for k in [
                            "status",
                            "plan",
                            "team",
                            "synthesis",
                            "assessment",
                            "response",
                            "events",
                            "usage",
                            "model_calls",
                        ]
                    }
                    errors = [json.loads(e["detail"]) for e in run["events"] if e["kind"] == "model_error"]
                    if any(e.get("http_status") in (401, 402, 403, 404, 429) for e in errors):
                        budget.stop.set()
                    row.update(
                        id=case["id"],
                        fault_type=case["fault"],
                        variant=variant,
                        repeat=repeat,
                        strategy=strategy,
                        customer_message=case["message"],
                        candidate=candidate.model_dump(),
                        expected_status=expected,
                        program_assessment=program,
                        latency_ms=(time.perf_counter() - started) * 1000,
                        infrastructure_errors=errors,
                    )
                    output.append(row)
                finally:
                    svc.close()
        return output

    print(
        json.dumps(
            {
                "report": str(args.output),
                "frozen_sha256": report["dataset_sha256"],
                "trajectories": len(jobs) * 2,
                "specialist_call_cap": budget.limit,
            }
        ),
        flush=True,
    )
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(pair, *job) for job in jobs]
        for future in as_completed(futures):
            report["rows"].extend(future.result())
            report["summary"] = summarize(report["rows"])
            report["calls_reserved"] = budget.used
            write_json(args.output, report)
            print(json.dumps({"done": len(report["rows"]), "summary": report["summary"]}), flush=True)
    report.update(
        status="completed" if len(report["rows"]) == len(jobs) * 2 else "incomplete", finished_at=now()
    )
    write_json(args.output, report)
    print(json.dumps({"status": report["status"], "summary": report["summary"]}), flush=True)


if __name__ == "__main__":
    main()
