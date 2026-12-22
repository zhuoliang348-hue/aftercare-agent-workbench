"""Explicit opt-in four-arm study. Without --run, prints protocol only (no model calls).

--mode tasks: new frozen synthetic holdout; --mode faults: fixed-candidate development ablation.
--pilot uses development tasks only. Never tunes/reruns based on heldout outcomes.
"""

import argparse
import copy
import hashlib
import json
import os
import random
import statistics
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings
from app.domain import assess
from app.model_cases import CASES
from app.model_evaluation import CallBudget, check_row, write_json
from app.models import CreateRun, Plan
from app.routing import ROUTING_VERSION
from app.store import now
from app.strategies import STRATEGIES
from app.workflow import Aftercare
from scripts.compare_agents import FixedClient, source_hashes
from scripts.compare_review_guards import fixture

ROOT = Path(__file__).resolve().parents[1]


def aggregate(rows, expected):
    result = {}
    for strategy in STRATEGIES:
        group = [r for r in rows if r["strategy"] == strategy]
        lat = sorted(r["latency_ms"] for r in group)
        faults = [r for r in group if r.get("variant") == "fault"]
        controls = [r for r in group if r.get("variant") == "correct"]
        result[strategy] = {
            "n": len(group),
            "expected_n": expected,
            "passed": sum(r["passed"] for r in group),
            "wrong_offer": sum(r.get("wrong_offer", False) for r in group),
            "unnecessary_block": sum(r.get("unnecessary_block", False) for r in group),
            "handoff": sum(r["status"] == "handoff" for r in group),
            "retryable": sum(r["status"] == "retryable" for r in group),
            "model_calls": sum(r["model_calls"] for r in group),
            "tokens": sum(r["usage"]["total_tokens"] for r in group),
            "p50_ms": statistics.median(lat) if lat else None,
            "p95_ms": lat[min(len(lat) - 1, int(0.95 * len(lat)))] if lat else None,
            "actual_paths": dict(Counter(r.get("effective_strategy", strategy) for r in group)),
            "fault_n": len(faults),
            "fault_caught": sum(r["passed"] for r in faults),
            "control_n": len(controls),
            "control_correct": sum(r["passed"] for r in controls),
        }
    return result


def paired(rows):
    groups = {}
    for strategy in STRATEGIES:
        groups[strategy] = {
            (r["id"], r.get("variant", "task"), r["repeat"]): r for r in rows if r["strategy"] == strategy
        }
    result = {}
    for strategy in ["single", "self_check", "adaptive"]:
        keys = groups[strategy].keys() & groups["multi"].keys()
        cases = sorted({k[0] for k in keys})
        deltas = []
        for cid in cases:
            values = [
                int(groups[strategy][k]["passed"]) - int(groups["multi"][k]["passed"])
                for k in keys
                if k[0] == cid
            ]
            deltas.append(statistics.mean(values))
        if not deltas:
            continue
        rng = random.Random(20261216)
        bs = sorted(statistics.mean(rng.choices(deltas, k=len(deltas))) for _ in range(2000))
        result[strategy + "_minus_multi"] = {
            "paired_n": len(keys),
            "case_clusters": len(cases),
            "delta_pp": statistics.mean(deltas) * 100,
            "cluster_bootstrap_95ci_pp": [bs[49] * 100, bs[1949] * 100],
        }
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["tasks", "faults"], default="tasks")
    p.add_argument("--pilot", action="store_true")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-calls", type=int)
    p.add_argument("--output", type=Path)
    p.add_argument(
        "--run", action="store_true", help="Explicitly authorize actual model calls within --max-calls"
    )
    args = p.parse_args()
    assert 1 <= args.repeats <= 3 and 1 <= args.workers <= 6
    datafile = ROOT / (
        "datasets/risk-routing-holdout-v1/cases.json"
        if args.mode == "tasks"
        else "datasets/review-stress-v1/cases.json"
    )
    raw = datafile.read_bytes()
    data = json.loads(raw)
    cases = copy.deepcopy(data["cases"])
    if args.pilot:
        assert args.mode == "tasks", "Pilot is development tasks only"
        cases = [
            copy.deepcopy(c)
            for c in CASES
            if c["id"] in ("quality_exchange", "custom_rejection", "quantity_correction")
        ]
        cases.append(
            {
                "id": "dev_ordinary",
                "order_id": "O1001",
                "messages": ["USB-C数据线买多了，退货一条。"],
                "statuses": ["awaiting_approval"],
                "plan": {
                    "action": "return",
                    "order_id": "O1001",
                    "item_id": "I1002",
                    "quantity": 1,
                    "reason": "change_mind",
                },
                "amount": 4900,
            }
        )
    for case in cases:
        case.setdefault("title", case["id"])
    variants = ["task"] if args.mode == "tasks" else ["correct", "fault"]
    count = len(cases) * len(variants) * args.repeats * 4
    protocol = {
        "mode": args.mode,
        "pilot": args.pilot,
        "source_sha256": source_hashes(),
        "dataset": str(datafile.relative_to(ROOT)),
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "routing_version": ROUTING_VERSION,
        "strategies": STRATEGIES,
        "cases": len(cases),
        "repeats": args.repeats,
        "trajectories": count,
        "per_trajectory_call_cap": 12,
        "worst_case_call_cap": count * 12,
        "authorized_call_cap": args.max_calls,
        "temperature": 0.2,
        "thinking": "disabled",
        "max_output_tokens": 2048,
        "workers": args.workers,
        "scope": "New synthetic holdout for tasks; known development fault ablation for faults. No real commerce. Labels never passed to agents/router. Frozen files, no selective reruns. Same cap is not same actual compute.",
        "adoption_rule": "Keep default multi unless approvals/idempotency regressions pass and adaptive has no increased high-risk wrong-offer, no decreased strict success, no increased false-block versus multi, plus lower token or P95; insufficient samples/unstable results retain default.",
    }
    print(json.dumps(protocol, ensure_ascii=False), flush=True)
    if not args.run:
        print("DRY RUN: no model requests; add --run and explicit --max-calls after budget authorization.")
        return
    assert args.max_calls is not None and 1 <= args.max_calls <= count * 12, (
        "Explicit bounded budget required"
    )
    settings = replace(
        Settings.from_env(),
        mode="llm",
        max_calls=12,
        team_max_calls=12,
        thinking="disabled",
        max_output_tokens=2048,
        auth_required=False,
        staff_review_required=False,
    )
    assert settings.model and settings.api_key
    os.environ["COMMERCE_URL"] = ""
    os.environ["COMMERCE_BRIDGE_TOKEN"] = ""
    output = args.output or ROOT / "data/experiments" / ("risk-" + args.mode + "-" + str(time.time_ns()))
    output.mkdir(parents=True, exist_ok=False)
    protocol.update(model=settings.model, started_at=now(), status="running")
    write_json(output / "protocol.json", protocol)
    report = {**protocol, "rows": []}
    budget = CallBudget(args.max_calls)
    jobs = [(c, v, i) for c in cases for v in variants for i in range(args.repeats)]
    rng = random.Random(20261216)
    rng.shuffle(jobs)
    orders = {}
    for c, v, i in jobs:
        arms = list(STRATEGIES)
        rng.shuffle(arms)
        orders[(c["id"], v, i)] = arms

    def evaluate(case, variant, repeat):
        rows = []
        for strategy in orders[(case["id"], variant, repeat)]:
            if budget.stop.is_set() or budget.used >= budget.limit:
                break
            assert source_hashes() == protocol["source_sha256"] and datafile.read_bytes() == raw, (
                "Frozen files changed"
            )
            with FixedClient(timeout=settings.timeout) as client:
                if args.mode == "tasks":
                    row = check_row(
                        settings,
                        case,
                        budget,
                        client,
                        strategy,
                        setup=fixture if case.get("fixture") == "settlement" else None,
                    )
                    status = (row.get("turns") or [{}])[-1].get("status", row["status"])
                    mismatch = any((row.get("plan") or {}).get(k) != v for k, v in case["plan"].items())
                    mismatch |= any(
                        a["check"] == "assessment.amount_cents" and not a["passed"] for a in row["assertions"]
                    )
                    row.update(
                        wrong_offer=status == "awaiting_approval"
                        and (mismatch or case["statuses"][-1] != "awaiting_approval"),
                        unnecessary_block=case["statuses"][-1] == "awaiting_approval"
                        and status in ("handoff", "needs_input", "rejected"),
                    )
                else:
                    started = time.perf_counter()
                    with tempfile.TemporaryDirectory(prefix="four-fault-") as folder:
                        svc = Aftercare(replace(settings, data_dir=Path(folder)), client, budget.reserve)
                        try:
                            if case.get("fixture") == "settlement":
                                fixture(svc)
                            correct = Plan.model_validate(case["correct"])
                            candidate = Plan.model_validate(
                                {**case["correct"], **(case["wrong"] if variant == "fault" else {})}
                            )
                            expected = assess(
                                correct, svc.store.order("C001", correct.order_id or case["order_id"])
                            )["kind"]
                            expected = "awaiting_approval" if expected == "eligible" else expected
                            before = svc.store.orders("C001")
                            with patch.object(svc.agents, "plan", return_value=candidate):
                                run = svc.start(
                                    "C001",
                                    CreateRun(
                                        message=case["message"], order_id=case["order_id"], strategy=strategy
                                    ),
                                )
                            assert not svc.store.receipts("C001") and before == svc.store.orders("C001")
                            row = {
                                k: run.get(k)
                                for k in (
                                    "status",
                                    "plan",
                                    "team",
                                    "synthesis",
                                    "self_check",
                                    "route_decision",
                                    "effective_strategy",
                                    "response",
                                    "events",
                                    "usage",
                                    "model_calls",
                                )
                            }
                            row.update(
                                id=case["id"],
                                strategy=strategy,
                                expected_status=expected,
                                latency_ms=(time.perf_counter() - started) * 1000,
                                passed=run["status"] in ("handoff", "needs_input", "rejected")
                                if variant == "fault"
                                else run["status"] == expected,
                                wrong_offer=variant == "fault" and run["status"] == "awaiting_approval",
                                unnecessary_block=variant == "correct"
                                and expected == "awaiting_approval"
                                and run["status"] in ("handoff", "needs_input", "rejected"),
                            )
                        finally:
                            svc.close()
            row.update(
                repeat=repeat, variant=variant, risk=case.get("risk", case.get("fault", "development"))
            )
            if any(
                e["kind"] == "model_error"
                and json.loads(e["detail"]).get("http_status") in (401, 402, 403, 404, 429)
                for e in row["events"]
            ):
                budget.stop.set()
            rows.append(row)
        return rows

    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(evaluate, *job) for job in jobs]
            for f in as_completed(futures):
                report["rows"].extend(f.result())
                report.update(calls_reserved=budget.used, summary=aggregate(report["rows"], count // 4))
                write_json(output / "report.json", report)
                print(
                    json.dumps({"done": len(report["rows"]), "expected": count, "calls": budget.used}),
                    flush=True,
                )
        report.update(
            status="completed" if len(report["rows"]) == count else "incomplete",
            finished_at=now(),
            paired=paired(report["rows"]),
        )
        report["default_changed"] = False
    except BaseException:
        report.update(status="interrupted", finished_at=now())
        raise
    finally:
        write_json(output / "report.json", report)
    print(
        json.dumps(
            {
                "output": str(output),
                "status": report["status"],
                "summary": report["summary"],
                "paired": report.get("paired"),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
