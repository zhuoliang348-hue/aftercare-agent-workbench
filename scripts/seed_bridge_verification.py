"""Create >1000 native sandbox orders/returns; verification containers ONLY.
No business entities deleted. One fixture return is converted to legacy metadata for replay.
"""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.verify_bridge import call, db

PREFIX = "PAGINATION_FIXTURE_V1_"


def create(i):
    oid = PREFIX + str(i)
    value = {
        "id": oid,
        "customer_id": "C001",
        "currency": "CNY",
        "items": [
            {"id": "LEGACY_ITEM", "name": "Pagination fixture cable", "price_cents": 4900, "quantity": 2}
        ],
    }
    call({"operation": "import_order", "key": "order:" + oid, "order": value}, index=i % 2)
    call(
        {
            "operation": "request_return",
            "key": "return:" + oid,
            "order_id": oid,
            "item_id": "LEGACY_ITEM",
            "quantity": 1,
        },
        index=i % 2,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".cache/verification/legacy-pagination-red.json"))
    output = parser.parse_args().output
    if output.exists():
        raise SystemExit("Existing red-test evidence retained. Use its fixture; do not overwrite it.")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for n, _ in enumerate(pool.map(create, range(1003)), 1):
            if n % 100 == 0:
                print("Created native order/return fixtures:", n, flush=True)
    page = call()
    rows = db(
        "SELECT id,metadata->>'aftercare_order_id' AS source FROM public.\"order\" WHERE deleted_at IS NULL AND metadata->>'aftercare_order_id' LIKE $1",
        [PREFIX + "%"],
    )
    returned = db(
        "SELECT id,metadata->>'aftercare_operation_key' AS key FROM public.return WHERE deleted_at IS NULL AND metadata->>'aftercare_operation_key' LIKE $1",
        ["return:" + PREFIX + "%"],
    )
    seen_orders = {o["id"] for o in page["orders"]}
    seen_returns = {r["id"] for r in page["returns"]}
    hidden_order = next(o for o in rows if o["id"] not in seen_orders)
    hidden_return = next(r for r in returned if r["id"] not in seen_returns)
    # Deliberately emulate a pre-migration entity in this isolated fixture only.
    db("DELETE FROM public.aftercare_operations WHERE operation_key=$1", [hidden_return["key"]])
    db(
        "UPDATE public.return SET metadata=metadata-'aftercare_request_hash' WHERE id=$1",
        [hidden_return["id"]],
    )
    report = {
        "scope": "bounded presentation path red; native records from new bridge; no production data",
        "orders_visible": len(page["orders"]),
        "returns_visible": len(page["returns"]),
        "hidden_source_order_key": hidden_order["source"],
        "hidden_return_key": hidden_return["key"],
        "legacy_order_id": hidden_return["key"].removeprefix("return:"),
        "legacy_item_id": "LEGACY_ITEM",
        "legacy_order_visible": False,
        "legacy_return_visible": False,
        "total_fixture_orders": len(rows),
        "total_fixture_returns": len(returned),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Bounded presentation page misses both native targets; saved:", output)


if __name__ == "__main__":
    main()
