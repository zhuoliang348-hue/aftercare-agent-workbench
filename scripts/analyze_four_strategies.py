"""Recompute four-arm metrics from preserved reports; no model calls or transactions."""

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.run_four_strategies import aggregate, paired


def analyze(path):
    raw = path.read_bytes()
    data = json.loads(raw)
    assert data["status"] == "completed" and len(data["rows"]) == 288
    identities = {(r["id"], r["variant"], r["repeat"], r["strategy"]) for r in data["rows"]}
    assert len(identities) == 288
    counts = Counter(r["strategy"] for r in data["rows"])
    assert set(counts.values()) == {72}
    assert sum(r["model_calls"] for r in data["rows"]) == data["calls_reserved"]
    result = {
        "report": str(path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "summary": aggregate(data["rows"], 72),
        "paired": paired(data["rows"]),
        "calls": data["calls_reserved"],
        "risk_groups": {},
        "failures": [],
    }
    for strategy in data["strategies"]:
        groups = {}
        for row in data["rows"]:
            if row["strategy"] != strategy:
                continue
            group = groups.setdefault(row["risk"], {"passed": 0, "n": 0, "wrong_offer": 0, "retryable": 0})
            group["n"] += 1
            group["passed"] += int(row["passed"])
            group["wrong_offer"] += int(row.get("wrong_offer", False))
            group["retryable"] += int(row["status"] == "retryable")
        result["risk_groups"][strategy] = groups
    for row in data["rows"]:
        if not row["passed"]:
            result["failures"].append(
                {
                    k: row.get(k)
                    for k in [
                        "id",
                        "strategy",
                        "repeat",
                        "variant",
                        "status",
                        "risk",
                        "response",
                        "plan",
                        "effective_strategy",
                        "model_calls",
                    ]
                }
                | {
                    "failed_assertions": [a for a in row.get("assertions", []) if not a["passed"]],
                    "turns": row.get("turns", []),
                    "team": row.get("team"),
                    "self_check": row.get("self_check"),
                }
            )
    if data["mode"] == "faults":
        result["fault_paired"] = paired([r for r in data["rows"] if r["variant"] == "fault"])
        result["control_paired"] = paired([r for r in data["rows"] if r["variant"] == "correct"])
        result["variant_breakdown"] = {
            s: {
                v: dict(
                    Counter(r["status"] for r in data["rows"] if r["strategy"] == s and r["variant"] == v)
                )
                for v in ["fault", "correct"]
            }
            for s in data["strategies"]
        }
    return result, data


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tasks", type=Path, default=Path("data/experiments/risk-four-end-to-end-v1/report.json"))
    p.add_argument("--faults", type=Path, default=Path("data/experiments/risk-four-faults-v1/report.json"))
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    assert not args.output.exists(), "Preserve existing derived report; choose a new filename"
    tasks, t = analyze(args.tasks)
    faults, f = analyze(args.faults)
    assert t["source_sha256"] == f["source_sha256"]
    c, d = tasks["summary"]["multi"], tasks["summary"]["adaptive"]
    result = {
        "tasks": tasks,
        "faults": faults,
        "default_changed": False,
        "decision": "Keep multi default. Adaptive strict success decreased; no production non-inferiority established. Self-check is a promising selectable option, not proved universally superior.",
        "adaptive_minus_multi_success_pp": (d["passed"] - c["passed"]) / 72 * 100,
        "adaptive_vs_multi_token_saving_pct": (1 - d["tokens"] / c["tokens"]) * 100,
        "scope": "24 new developer-authored synthetic cases plus 12 known fault-ablation cases; not production accuracy. Three repeats are clustered by case.",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "tasks": tasks["summary"],
                "faults": faults["summary"],
                "default_changed": False,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
