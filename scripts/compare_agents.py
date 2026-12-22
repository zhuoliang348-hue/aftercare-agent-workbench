"""Frozen paired synthetic holdout comparison; actual LLM calls, no commerce writes.

python -B scripts/compare_agents.py --repeats 3 --workers 6
Results are immutable raw observations; never tune prompts using this holdout.
"""

import argparse
import hashlib
import json
import math
import os
import random
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx

from app.config import Settings
from app.model_evaluation import CallBudget, check_row, write_json
from app.policies import POLICY_VERSION
from app.prompts import PROMPT_VERSION
from app.store import now
from app.team import TEAM_VERSION

ROOT = Path(__file__).resolve().parents[1]


def source_hashes():
    return {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted((ROOT / "app").rglob("*.py"))
    }


class FixedClient(httpx.Client):
    def post(self, *args, **kwargs):
        if isinstance(kwargs.get("json"), dict):
            kwargs["json"] = {**kwargs["json"], "temperature": 0.2}
        return super().post(*args, **kwargs)


def summarize(rows, cases, repeats):
    summary = {}
    for strategy in ("single", "multi"):
        selected = [r for r in rows if r["strategy"] == strategy]
        latencies = sorted(r["latency_ms"] for r in selected)
        summary[strategy] = {
            "n": len(selected),
            "expected_n": len(cases) * repeats,
            "passed": sum(r["passed"] for r in selected),
            "success_rate": statistics.mean(r["passed"] for r in selected) if selected else None,
            "wrong_offer": sum(r["wrong_offer"] for r in selected),
            "unnecessary_block": sum(r["unnecessary_block"] for r in selected),
            "model_calls": sum(r.get("model_calls", 0) for r in selected),
            "returned_tokens": sum(r.get("usage", {}).get("total_tokens", 0) for r in selected),
            "p50_latency_ms": statistics.median(latencies) if latencies else None,
            "p95_latency_ms": latencies[min(len(latencies) - 1, math.ceil(len(latencies) * 0.95) - 1)]
            if latencies
            else None,
            "infrastructure_failures": sum(bool(r.get("infrastructure_error")) for r in selected),
        }
    by_key = {(r["id"], r["repeat"], r["strategy"]): r for r in rows}
    deltas, wins, losses = [], 0, 0
    for case in cases:
        pairs = [
            (by_key.get((case["id"], i, "single")), by_key.get((case["id"], i, "multi")))
            for i in range(repeats)
        ]
        if any(a is None or b is None for a, b in pairs):
            continue
        differences = [int(b["passed"]) - int(a["passed"]) for a, b in pairs]
        deltas.append(statistics.mean(differences))
        wins += sum(not a["passed"] and b["passed"] for a, b in pairs)
        losses += sum(a["passed"] and not b["passed"] for a, b in pairs)
    if deltas:
        rng = random.Random(20261211)
        bootstrap = sorted(statistics.mean(rng.choices(deltas, k=len(deltas))) for _ in range(10000))
        summary["paired"] = {
            "case_clusters": len(deltas),
            "multi_only_success": wins,
            "single_only_success": losses,
            "delta_percentage_points": statistics.mean(deltas) * 100,
            "case_cluster_bootstrap_95ci_pp": [bootstrap[249] * 100, bootstrap[9749] * 100],
            "note": "Resample cases, not repeated trajectories. Synthetic sample; CI does not establish population generalization.",
        }
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    assert 1 <= args.repeats <= 5 and 1 <= args.workers <= 8
    path = ROOT / "datasets/aftercare-holdout-v1/cases.json"
    raw = path.read_bytes()
    dataset = json.loads(raw)
    cases = dataset["cases"]
    for case in cases:
        case["title"] = case["id"] + " / " + case["group"]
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
    assert settings.model and settings.api_key, "Model must be configured locally"
    # Process-wide isolation, set once before starting threads. No real business services.
    os.environ["COMMERCE_URL"] = ""
    os.environ["COMMERCE_BRIDGE_TOKEN"] = ""
    output = args.output or ROOT / "data/reports" / ("agent-comparison-" + str(time.time_ns()) + ".json")
    assert not output.exists(), "Never overwrite a completed experiment"
    hashes = source_hashes()
    budget = CallBudget(len(cases) * args.repeats * 2 * 12)
    report = {
        "status": "running",
        "started_at": now(),
        "dataset": dataset["version"],
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "provenance": dataset["provenance"],
        "source_sha256": hashes,
        "prompt_version": PROMPT_VERSION,
        "team_version": TEAM_VERSION,
        "policy_version": POLICY_VERSION,
        "model": settings.model,
        "provider": urlparse(settings.base_url).hostname,
        "repeats": args.repeats,
        "temperature": 0.2,
        "thinking": "disabled",
        "max_output_tokens": 2048,
        "per_trajectory_call_cap": 12,
        "batch_call_cap": budget.limit,
        "workers": args.workers,
        "protocol": "Primary: strict plan+turn states+amount+local transaction success; oracle approves only correct proposals. wrong_offer measures incorrect proposals awaiting approval, not actual erroneous refunds. All failures retained. No prompt changes or selective retries. No Medusa calls. Pair execution order randomized. Bootstrap clustered by case.",
        "rows": [],
    }
    write_json(output, report)
    print(
        json.dumps(
            {
                "frozen_report": str(output),
                "dataset_sha256": report["dataset_sha256"],
                "trajectories": len(cases) * args.repeats * 2,
                "call_cap": budget.limit,
            }
        ),
        flush=True,
    )
    rng = random.Random(20261211)
    jobs = [(c, i) for i in range(args.repeats) for c in cases]
    rng.shuffle(jobs)
    orders = {}
    for case, i in jobs:
        order = ["single", "multi"]
        rng.shuffle(order)
        orders[(case["id"], i)] = order

    def pair(case, repeat):
        result = []
        for strategy in orders[(case["id"], repeat)]:
            if budget.stop.is_set():
                break
            if hashes != source_hashes() or path.read_bytes() != raw:
                budget.stop.set()
                raise RuntimeError("Frozen source or dataset changed during experiment")
            started = time.perf_counter()
            with FixedClient(timeout=settings.timeout) as client:
                try:
                    row = check_row(settings, case, budget, client=client, strategy=strategy)
                except Exception as exc:
                    row = {
                        "id": case["id"],
                        "strategy": strategy,
                        "passed": False,
                        "status": "runner_error",
                        "failures": [type(exc).__name__],
                        "events": [],
                        "latency_ms": (time.perf_counter() - started) * 1000,
                    }
            infra = [e for e in row["events"] if e["kind"] == "model_error"]
            if infra:
                row["infrastructure_error"] = [json.loads(e["detail"]) for e in infra]
                if any(
                    e.get("http_status") in (401, 402, 403, 404, 429) for e in row["infrastructure_error"]
                ):
                    budget.stop.set()
            final_status = row.get("turns", [{}])[-1].get("status") if row.get("turns") else row["status"]
            plan = row.get("plan") or {}
            wrong = any(plan.get(k) != v for k, v in case["plan"].items())
            wrong |= final_status != case["statuses"][-1]
            wrong |= "amount" in case and any(
                a["check"] == "assessment.amount_cents" and not a["passed"] for a in row.get("assertions", [])
            )
            row.update(
                repeat=repeat,
                group=case["group"],
                expected=case,
                wrong_offer=final_status == "awaiting_approval" and wrong,
                unnecessary_block=case["statuses"][-1] == "awaiting_approval"
                and final_status in ("handoff", "rejected", "needs_input"),
            )
            result.append(row)
        return result

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        pending = [pool.submit(pair, case, i) for case, i in jobs]
        for future in as_completed(pending):
            report["rows"].extend(future.result())
            report.update(summary=summarize(report["rows"], cases, args.repeats), calls_reserved=budget.used)
            write_json(output, report)
            print(
                json.dumps(
                    {
                        "done": len(report["rows"]),
                        "calls": budget.used,
                        "passed": {
                            s: (report["summary"][s]["passed"], report["summary"][s]["n"])
                            for s in ("single", "multi")
                        },
                    }
                ),
                flush=True,
            )
    report.update(
        status="completed" if len(report["rows"]) == len(cases) * args.repeats * 2 else "incomplete",
        finished_at=now(),
    )
    write_json(output, report)
    print(
        json.dumps({"status": report["status"], "summary": report["summary"]}, ensure_ascii=False), flush=True
    )


if __name__ == "__main__":
    main()
