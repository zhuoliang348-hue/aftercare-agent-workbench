"""Import a completed isolated report without issuing any model or business request.

Keep the app stopped, or ensure no evaluation starts during import and restart.
Restart the app after import so its in-memory evaluation manager reads the pointer.
"""

import argparse
import json
import re
from pathlib import Path


def import_report(source, data_dir):
    report = json.loads(source.read_text(encoding="utf-8"))
    job_id = report.get("id", "")
    if not re.fullmatch(r"eval_[0-9a-f]{16}", job_id):
        raise ValueError("Invalid report identifier")
    if report.get("status") != "completed" or report.get("mode") != "llm":
        raise ValueError("Only completed model evaluation reports can be imported")
    strategy = report.get("strategy")
    if strategy not in ("single", "self_check", "multi", "adaptive") or any(
        row.get("strategy") != strategy for row in report.get("cases", [])
    ):
        raise ValueError("The report must use one supported strategy")
    directory = data_dir / "model-evaluations"
    pointer = directory / "latest.json"
    if pointer.exists():
        current_id = json.loads(pointer.read_text(encoding="utf-8"))["id"]
        if not re.fullmatch(r"eval_[0-9a-f]{16}", current_id):
            raise ValueError("Invalid current report pointer")
        current = json.loads((directory / f"{current_id}.json").read_text(encoding="utf-8"))
        if current.get("status") in ("running", "cancelling"):
            raise ValueError("An evaluation is running; wait for it to finish before importing")
    target = directory / f"{job_id}.json"
    if target.exists() and json.loads(target.read_text(encoding="utf-8")) != report:
        raise ValueError("A different report already uses this identifier")
    directory.mkdir(parents=True, exist_ok=True)
    for path, value in ((target, report), (pointer, {"id": job_id})):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    print(json.dumps({"imported": job_id, "cases": len(report["cases"]), "restart_required": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    import_report(args.source, args.data_dir)
