"""Medusa Order Module adapter. An RMA request is not a payment refund."""

import hashlib
import json
import os

import httpx

from .store import now


class Commerce:
    def __init__(self, store, url=None, token=None, client=None):
        self.store = store
        self.url = (url if url is not None else os.getenv("COMMERCE_URL", "")).rstrip("/")
        self.token = token if token is not None else os.getenv("COMMERCE_BRIDGE_TOKEN", "")
        self.client = client
        with store.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS commerce_operations (operation_key TEXT PRIMARY KEY, "
                "run_id TEXT, status TEXT, backend_id TEXT, result TEXT, updated_at TEXT)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_commerce_run ON commerce_operations(run_id)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS commerce_requests(operation_key TEXT PRIMARY KEY,request_hash TEXT NOT NULL,request_json TEXT NOT NULL)"
            )

    @property
    def enabled(self):
        return bool(self.url and self.token)

    def _call(self, method, payload=None, params=None):
        if not self.enabled:
            raise ValueError("Medusa sandbox is not configured")
        with httpx.Client(timeout=20) if self.client is None else _Borrowed(self.client) as client:
            response = client.request(
                method,
                self.url + "/aftercare",
                json=payload,
                params=params,
                headers={"Authorization": "Bearer " + self.token},
            )
            response.raise_for_status()
            return response.json()

    def snapshot(self):
        return self._call("GET")

    def sync_order(self, order):
        source = json.loads(json.dumps(order))
        with self.store.connect() as db:
            local = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT item_id,SUM(quantity) FROM operations WHERE order_id=? AND action IN ('return','exchange') GROUP BY item_id",
                    (order["id"],),
                )
            }
            for r in db.execute(
                "SELECT s.snapshot FROM operation_settlements s JOIN operations o ON o.run_id=s.run_id WHERE o.order_id=?",
                (order["id"],),
            ):
                for gift in json.loads(r[0]).get("gift_returns", []):
                    local[gift["item_id"]] = local.get(gift["item_id"], 0) + gift["quantity"]
        for item in source["items"]:
            item["historical_serviced"] = max(0, item.get("serviced", 0) - local.get(item["id"], 0))
        return self._call(
            "POST", {"operation": "import_order", "key": "order:" + order["id"], "order": source}
        )

    def operation(self, run_id):
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM commerce_operations WHERE run_id=?", (run_id,)).fetchone()
            if not row:
                return None
            value = dict(row)
            value["result"] = json.loads(value["result"])
            return value

    def _save(self, key, run_id, status, backend_id=None, result=None):
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO commerce_operations VALUES(?,?,?,?,?,?) ON CONFLICT(operation_key) "
                "DO UPDATE SET status=excluded.status,backend_id=excluded.backend_id,"
                "result=excluded.result,updated_at=excluded.updated_at",
                (key, run_id, status, backend_id, json.dumps(result or {}, ensure_ascii=False), now()),
            )
        return self.operation(run_id)

    def submit(self, receipt, order):
        """Reconcile before resubmitting the stable run_id key; transport failure stays uncertain."""
        run_id = receipt["run_id"]
        key = "return:" + run_id
        payload = {
            "operation": "request_return",
            "key": key,
            "order_id": order["id"],
            "item_id": receipt["item_id"],
            "quantity": receipt["quantity"],
            "additional_items": sorted(
                (receipt.get("settlement") or {}).get("gift_returns", []), key=lambda i: i["item_id"]
            ),
            "refund_quote": receipt.get("settlement"),
        }
        encoded = json.dumps(
            {k: v for k, v in payload.items() if k != "key"},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        request_hash = hashlib.sha256(encoded.encode()).hexdigest()
        with self.store.connect() as db:
            old = db.execute(
                "SELECT request_hash FROM commerce_requests WHERE operation_key=?", (key,)
            ).fetchone()
            if old and old[0] != request_hash:
                raise ValueError("原业务键请求内容发生冲突，不能修改已登记的商品、数量或结算内容")
            db.execute("INSERT OR IGNORE INTO commerce_requests VALUES(?,?,?)", (key, request_hash, encoded))
        existing = self.operation(run_id)
        if existing and existing["status"] in ("requested", "unsupported"):
            return existing
        if not self.enabled:
            return {"status": "disabled", "message": "Medusa sandbox is not configured"}
        if receipt["action"] != "return":
            return self._save(
                key,
                run_id,
                "unsupported",
                result={
                    "message": "This adapter supports return requests only; no external cancellation, exchange or payment occurred."
                },
            )
        self._save(key, run_id, "uncertain")
        try:
            lookup = self._call("GET", params={"operation_key": key})
            if not lookup.get("exact"):
                raise ValueError(
                    "Bridge exact lookup is unavailable; never infer absence from a display page"
                )
            if lookup.get("result"):
                previous = self._call("POST", payload)["result"]
                return self._save(key, run_id, "requested", previous["id"], previous)
            if lookup.get("operation") and lookup["operation"].get("state") != "confirmed_absent":
                raise ValueError("External operation remains unresolved; do not resubmit an unknown result")
            self.sync_order(order)
            result = self._call(
                "POST",
                payload,
            )["result"]
            return self._save(key, run_id, "requested", result["id"], result)
        except (httpx.HTTPError, ValueError, KeyError):
            return self._save(
                key,
                run_id,
                "uncertain",
                result={
                    "message": "External result not confirmed. Query the same operation key before retry; no refund is claimed."
                },
            )


class _Borrowed:
    def __init__(self, client):
        self.client = client

    def __enter__(self):
        return self.client

    def __exit__(self, *_):
        return False
