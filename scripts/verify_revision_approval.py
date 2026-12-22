"""Isolated API regression. Run python -B scripts/verify_revision_approval.py [--medusa].

No model calls. Local data is temporary. --medusa creates uniquely named sandbox orders/RMAs.
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def verify(real=False):
    config = dotenv_values(".env.commerce") if real else {}
    environment = {
        "COMMERCE_URL": os.getenv("VERIFICATION_COMMERCE_URL", "http://127.0.0.1:9000")
        if real
        else "http://medusa.test",
        "COMMERCE_BRIDGE_TOKEN": os.getenv("VERIFICATION_COMMERCE_TOKEN")
        or config.get("COMMERCE_BRIDGE_TOKEN", "isolated-test"),
    }
    returns, creations = {}, []
    lose_response = set()

    def transport(request):
        if request.method == "GET":
            if request.url.params.get("operation_key"):
                return httpx.Response(
                    200,
                    json={
                        "exact": True,
                        "operation": None,
                        "result": returns.get(request.url.params["operation_key"]),
                    },
                )
            return httpx.Response(200, json={"returns": list(returns.values())})
        body = json.loads(request.content)
        if body["operation"] == "import_order":
            return httpx.Response(200, json={"result": {"id": body["order"]["id"]}})
        key = body["key"]
        if key not in returns:
            creations.append(body)
            returns[key] = {
                "id": "ret_" + key,
                "metadata": {"aftercare_operation_key": key},
                "items": [{"item_id": body["item_id"], "quantity": body["quantity"]}],
            }
        if key in lose_response:
            lose_response.remove(key)
            raise httpx.ReadTimeout("response lost after external commit", request=request)
        return httpx.Response(200, json={"result": returns[key]})

    with (
        tempfile.TemporaryDirectory(prefix="aftercare-approval-") as directory,
        patch.dict(os.environ, environment),
    ):
        app = create_app(
            Settings(data_dir=Path(directory), mode="demo", auth_required=True, staff_review_required=True)
        )
        with TestClient(app) as client, httpx.Client(transport=httpx.MockTransport(transport)) as mock_client:
            svc = app.state.service
            if not real:
                svc.commerce.client = mock_client
            credentials = dict(
                line.split("\t")[:2]
                for line in (Path(directory) / "local-accounts.txt").read_text().splitlines()
            )
            for role in ("customer", "support", "admin"):
                assert (
                    client.post(
                        "/api/auth/login", json={"username": role, "password": credentials[role]}
                    ).status_code
                    == 200
                )
            sequence = time.time_ns() // 1000

            def api(path, body=None, role="customer", expected=200):
                response = client.request(
                    "POST" if body is not None else "GET",
                    "/api" + path,
                    headers={"X-Workspace": role},
                    json=body,
                )
                assert response.status_code == expected, (path, response.status_code, response.text)
                return response.json()

            def fresh(timeout=False):
                nonlocal sequence
                sequence += 1
                oid, keyboard, cable = (
                    "O88" + str(sequence),
                    "I88" + str(sequence) + "1",
                    "I88" + str(sequence) + "2",
                )
                with svc.store.connect() as db:
                    db.execute(
                        "INSERT INTO orders VALUES(?,'C001','delivered',datetime('now','-1 day')||'+00:00',0)",
                        (oid,),
                    )
                    for iid, name, price, quantity in [
                        (keyboard, "机械键盘", 39900, 1),
                        (cable, "USB-C 数据线", 4900, 2),
                    ]:
                        db.execute(
                            "INSERT INTO items VALUES(?,?,?,?,?,0,0,0)", (iid, oid, name, price, quantity)
                        )
                run = api(
                    "/jobs",
                    {
                        "message": f"{oid} {keyboard} 不想要，退货 数量1",
                        "order_id": oid,
                        "strategy": os.getenv("VERIFICATION_STRATEGY", "multi"),
                        "simulate_timeout": timeout,
                    },
                    expected=202,
                )
                for _ in range(100):
                    run = api(f"/runs/{run['id']}")
                    if run["status"] != "running":
                        break
                    time.sleep(0.01)
                assert run["status"] == "awaiting_approval", run["response"]
                return run, oid, cable

            def confirm(run):
                return api(
                    f"/runs/{run['id']}/resume",
                    {"revision": run["revision"], "approve": True, "approval_token": run["approval_token"]},
                )

            def decide(run, action="approve", expected=200, **overrides):
                return api(
                    f"/desk/{run['id']}/{action}",
                    {"revision": run["revision"], "approval_token": run["approval_token"], **overrides},
                    role="support",
                    expected=expected,
                )

            def immutable(run):
                return (
                    svc.ops.review(run["id"]),
                    svc.store.receipt(run["id"]),
                    svc.commerce.operation(run["id"]),
                )

            def completed(run, item, quantity):
                assert run["status"] == "completed", run["response"]
                assert run["review"]["status"] == "approved"
                assert run["receipt"]["item_id"] == item and run["receipt"]["quantity"] == quantity
                assert (
                    run["execution"]["local"] == "registered" and run["execution"]["external"] == "requested"
                )
                key = "return:" + run["id"]
                result = svc.commerce._call("GET", params={"operation_key": key})["result"]
                matches = [result] if result else []
                assert len(matches) == 1 and int(matches[0]["items"][0]["quantity"]) == quantity
                if real:
                    native_order = svc.commerce._call(
                        "GET", params={"source_order_id": run["receipt"]["order_id"]}
                    )["result"]
                    native_item = next(
                        i
                        for i in native_order["items"]
                        if i.get("metadata", {}).get("aftercare_item_id") == item
                    )
                    assert matches[0]["items"][0]["item_id"] == native_item["id"]
                with svc.store.connect() as db:
                    assert (
                        db.execute("SELECT COUNT(*) FROM operations WHERE run_id=?", (run["id"],)).fetchone()[
                            0
                        ]
                        == 1
                    )

            v1, _, _ = fresh()
            api(f"/desk/{v1['id']}/approve", {"revision": 1}, expected=403)
            confirm(v1)
            before = immutable(v1)
            with patch.object(svc, "validate_resume", side_effect=ValueError("checkpoint preflight failed")):
                decide(v1, expected=409)
            assert immutable(v1) == before
            done = decide(v1)
            completed(done, v1["plan"]["item_id"], 1)
            before = immutable(done)
            decide(v1, expected=409)
            assert immutable(done) == before
            print(
                "PASS v1 approval, local receipt + one external RMA; duplicate/unauthorized approval blocked; failed preflight leaves review unchanged"
            )

            for reject in (False, True):
                old, oid, cable = fresh()
                confirm(old)
                decide(old, "claim")
                revised = decide(old, "revise", message=f"{oid} {cable} 不想要，退货 数量2")
                assert revised["id"] == old["id"] and revised["revision"] == 2
                before = immutable(revised)
                api(
                    f"/runs/{old['id']}/resume",
                    {"revision": 1, "approve": True, "approval_token": old["approval_token"]},
                    expected=409,
                )
                decide(old, expected=409)
                decide(revised, approval_token=old["approval_token"], expected=409)
                decide(revised, expected=409)  # no current customer confirmation
                assert immutable(revised) == before
                confirm(revised)
                with svc.store.connect() as db:
                    db.execute("UPDATE reviews SET confirmed_revision=1 WHERE run_id=?", (old["id"],))
                before = immutable(revised)
                decide(revised, expected=409)
                assert immutable(revised) == before
                with svc.store.connect() as db:
                    db.execute("UPDATE reviews SET confirmed_revision=2 WHERE run_id=?", (old["id"],))
                final = decide(revised, "reject" if reject else "approve")
                if reject:
                    assert final["status"] == final["review"]["status"] == "rejected"
                    assert final["receipt"] is None and final["commerce"] is None
                else:
                    completed(final, cable, 2)
                print(
                    "PASS v2",
                    "rejection" if reject else "revised item/quantity approval",
                    "; stale confirmation/token leave state unchanged",
                )

            # Reproduce the legacy inconsistency, then recover through the staff API.
            old, oid, cable = fresh()
            confirm(old)
            revised = decide(old, "revise", message=f"{oid} {cable} 不想要，退货 数量2")
            confirm(revised)
            svc.ops.decide(revised["id"], "support", "approved", "reproduce old API ordering")
            assert svc.view(revised["id"])["execution"]["recovery_required"]
            recovered = decide(revised, "recover")
            completed(recovered, cable, 2)
            again = decide(revised, "recover")
            assert again["receipt"]["id"] == recovered["receipt"]["id"]
            print("PASS existing approved-but-not-executed v2 recovery and repeated recovery")

            timed, _, _ = fresh(timeout=True)
            confirm(timed)
            pending = decide(timed)
            assert pending["status"] == "retryable" and pending["receipt"]
            resumed = decide(timed, "recover")
            completed(resumed, timed["plan"]["item_id"], 1)
            assert pending["receipt"]["id"] == resumed["receipt"]["id"]
            print("PASS post-commit timeout recovery reuses receipt and external key")

            if not real:
                unknown, _, _ = fresh()
                confirm(unknown)
                lose_response.add("return:" + unknown["id"])
                uncertain = decide(unknown)
                assert uncertain["status"] == "retryable" and uncertain["commerce"]["status"] == "uncertain"
                before = len(creations)
                # A lost checkpoint must not turn an uncertain external operation into completed.
                svc.conn.execute("DELETE FROM checkpoints WHERE thread_id=?", (unknown["id"],))
                svc.conn.commit()
                with patch.object(svc.commerce, "_call", side_effect=httpx.ConnectError("offline")):
                    still_unknown = api(f"/runs/{unknown['id']}/retry", {})
                assert (
                    still_unknown["status"] == "retryable"
                    and still_unknown["commerce"]["status"] == "uncertain"
                )
                recovered = decide(unknown, "recover")
                completed(recovered, unknown["plan"]["item_id"], 1)
                assert len(creations) == before
                print(
                    "PASS external response lost: uncertain displayed, snapshot reconciliation creates no duplicate"
                )
            print("SERVICE:", "real Medusa sandbox" if real else "httpx MockTransport", "; LLM calls: 0")


if __name__ == "__main__":
    verify("--medusa" in sys.argv)
