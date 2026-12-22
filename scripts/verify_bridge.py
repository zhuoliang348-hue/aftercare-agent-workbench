"""Real isolated Medusa acceptance. Requires compose.verification.yaml (19001/19003).
Uses ONLY the named verification containers and their disposable database.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx

from app.commerce import Commerce
from app.settlement import checkout, quote
from app.store import Store

DOCKER = str(Path.home() / "AppData/Local/Programs/DockerDesktop/resources/bin/docker.exe")
BASES = ["http://127.0.0.1:19001/aftercare", "http://127.0.0.1:19003/aftercare"]
TOKEN = "isolated-verification-only"
HEADERS = {"Authorization": "Bearer " + TOKEN}


def db(sql, params=()):
    code = "const{Pool}=require('pg');let s='';process.stdin.on('data',x=>s+=x);process.stdin.on('end',async()=>{const p=new Pool({connectionString:process.env.DATABASE_URL});try{const x=JSON.parse(s);console.log(JSON.stringify((await p.query(x.sql,x.params)).rows||[]))}catch(e){console.error(e.message);process.exitCode=1}finally{await p.end()}})"
    r = subprocess.run(
        [DOCKER, "exec", "-i", "aftercare-verification-medusa-1", "node", "-e", code],
        input=json.dumps({"sql": sql, "params": list(params)}),
        text=True,
        capture_output=True,
        timeout=40,
    )
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def call(body=None, params=None, index=0, status=None):
    with httpx.Client(timeout=60) as c:
        r = c.request("POST" if body else "GET", BASES[index], headers=HEADERS, json=body, params=params)
    if status is not None:
        assert r.status_code == status, (r.status_code, r.text)
    else:
        assert r.is_success, (r.status_code, r.text)
    return r.json()


def main():
    prefix = "accept_" + str(time.time_ns())
    output = Path("data/reports") / (prefix + ".json")
    results = []

    def passed(name, **facts):
        results.append({"test": name, "passed": True, **facts})
        print("PASS", name, flush=True)
        save()

    def save():
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {"scope": "isolated real Medusa/PostgreSQL; no payments", "results": results},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def order(suffix, quantity=3):
        oid = prefix + "_" + suffix
        value = {
            "id": oid,
            "customer_id": "C001",
            "currency": "CNY",
            "items": [
                {"id": "MAIN", "name": "Acceptance cable", "price_cents": 4900, "quantity": quantity},
                {"id": "GIFT", "name": "Gift", "price_cents": 0, "quantity": 1},
            ],
        }
        native = call({"operation": "import_order", "key": "order:" + oid, "order": value})["result"]
        return oid, native

    def request(oid, key, qty=1, **kwargs):
        return {
            "operation": "request_return",
            "key": key,
            "order_id": oid,
            "item_id": "MAIN",
            "quantity": qty,
            **kwargs,
        }

    def count(key):
        return int(
            db(
                "SELECT count(*) AS n FROM public.return WHERE deleted_at IS NULL AND metadata->>'aftercare_operation_key'=$1",
                [key],
            )[0]["n"]
        )

    try:
        for index in range(2):
            call(params={"operation_key": "health_probe"}, index=index)
        red = Path(os.getenv("VERIFICATION_PAGINATION_FIXTURE", ".cache/verification/legacy-pagination-red.json"))
        if not red.exists():
            raise RuntimeError(
                "Prepare isolated pagination fixture first: python -B scripts/seed_bridge_verification.py"
            )
        if red.exists():
            fixture = json.loads(red.read_text())
            hidden = call(params={"source_order_id": fixture["hidden_source_order_key"]})["result"]
            assert hidden
            old = call(params={"operation_key": fixture.get("hidden_return_key", "return:LEGACY_TARGET")})[
                "result"
            ]
            assert old
            replay = {
                "operation": "request_return",
                "key": fixture.get("hidden_return_key", "return:LEGACY_TARGET"),
                "order_id": fixture.get("legacy_order_id", "LEGACY_TARGET"),
                "item_id": fixture.get("legacy_item_id", "LEGACY_ITEM"),
                "quantity": 1,
            }
            assert call(replay)["result"]["id"] == old["id"] and count(replay["key"]) == 1
            call({**replay, "quantity": 2}, status=409)
            passed("legacy exact lookup beyond display page", source_order=hidden["id"], return_id=old["id"])
        oid, native = order("concurrent")
        key = prefix + "_same"
        body = request(
            oid,
            key,
            additional_items=[{"item_id": "GIFT", "quantity": 1}],
            refund_quote={"cash_refund_cents": 4900},
        )
        with ThreadPoolExecutor(max_workers=20) as pool:
            answers = list(pool.map(lambda i: call(body, index=i % 2), range(20)))
        ids = {a["result"]["id"] for a in answers}
        assert len(ids) == 1 and count(key) == 1
        passed(
            "20 concurrent requests across two bridge processes",
            native_return_ids=list(ids),
            native_count=count(key),
        )
        for changed in [
            {"quantity": 2},
            {"item_id": "GIFT", "additional_items": []},
            {"additional_items": []},
            {"refund_quote": {"cash_refund_cents": 4901}},
        ]:
            call({**body, **changed}, status=409)
        assert count(key) == 1
        passed("same-key quantity/item/gift/settlement conflicts rejected")
        last, last_native = order("last", quantity=1)

        def compete(i):
            with httpx.Client(timeout=60) as c:
                return c.post(BASES[i], headers=HEADERS, json=request(last, prefix + "_last" + str(i)))

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(r.status_code for r in pool.map(compete, range(2)))
        assert statuses == [201, 409], statuses
        total = db(
            "SELECT sum(i.quantity) AS n FROM public.return_item i JOIN public.return r ON r.id=i.return_id WHERE r.order_id=$1 AND r.deleted_at IS NULL AND r.canceled_at IS NULL AND i.deleted_at IS NULL",
            [last_native["id"]],
        )[0]["n"]
        assert int(total) == 1
        passed("different keys compete for last item", statuses=statuses, native_quantity=int(total))
        # Many valid historical partial returns; capacity must not use a bounded list.
        many, many_native = order("history", quantity=999)
        main = next(i for i in many_native["items"] if i["metadata"]["aftercare_item_id"] == "MAIN")
        db(
            "INSERT INTO public.return(id,order_id,order_version,metadata) SELECT $1||i,$2,1,jsonb_build_object('aftercare_operation_key',$1||i) FROM generate_series(1,998) i",
            [prefix + "_hist_", many_native["id"]],
        )
        db(
            "INSERT INTO public.return_item(id,return_id,item_id,quantity,raw_quantity) SELECT $1||'i'||i,$1||i,$2,1,jsonb_build_object('value','1','precision',20) FROM generate_series(1,998) i",
            [prefix + "_hist_", main["id"]],
        )
        call(request(many, prefix + "_over_history", qty=2), status=409)
        assert call(request(many, prefix + "_last_history"))["result"]
        passed("complete historical partial-return quantity accounting", historical_partials=998)
        # Already-cancelled returns release capacity but keep their original idempotency identity.
        canceled, cn = order("cancelled", quantity=2)
        ckey = prefix + "_cancelled"
        first = call(request(canceled, ckey))["result"]
        db("UPDATE public.return SET canceled_at=now() WHERE id=$1", [first["id"]])
        assert call(request(canceled, ckey))["result"]["id"] == first["id"]
        assert call(request(canceled, prefix + "_after_cancel", qty=2))["result"]
        passed("cancelled return excluded from active quantity; original key unchanged")
        # History and cash allocation are enforced externally as well as in the application.
        finance = prefix + "_finance"
        source = {
            "id": finance,
            "customer_id": "C001",
            "currency": "CNY",
            "items": [
                {
                    "id": "MAIN",
                    "name": "Finance item",
                    "quantity": 2,
                    "price_cents": 10000,
                    "serviced": 1,
                    "historical_serviced": 1,
                },
                {
                    "id": "GIFT",
                    "name": "Gift",
                    "quantity": 1,
                    "price_cents": 0,
                    "serviced": 0,
                    "historical_serviced": 0,
                },
            ],
        }
        source["settlement"] = checkout(
            source,
            coupon=0,
            promotion=0,
            points_discount=0,
            points_used=0,
            shipping=0,
            gifts=("GIFT",),
            prior_refunded=10000,
        )
        call({"operation": "import_order", "key": "order:" + finance, "order": source})
        correct = quote(source, "MAIN", 1)
        call(
            request(
                finance,
                prefix + "_cash_over",
                refund_quote={**correct, "cash_refund_cents": 15000},
                additional_items=[{"item_id": "GIFT", "quantity": 1}],
            ),
            status=409,
        )
        call(request(finance, prefix + "_history_over", qty=2, refund_quote=correct), status=409)
        call(request(finance, prefix + "_gift_missing", refund_quote=correct), status=409)
        valid = request(
            finance,
            prefix + "_cash_ok",
            refund_quote=correct,
            additional_items=[{"item_id": "GIFT", "quantity": 1}],
        )
        assert call(valid)["result"] and count(valid["key"]) == 1
        passed(
            "historical serviced baseline, allocated cash cap and required gift enforced",
            historical_cash=10000,
            new_cash=correct["cash_refund_cents"],
        )
        # An unknown pending operation with no visible entity is not evidence of non-execution.
        unknown, unknown_native = order("unknown")
        unknown_key = "return:" + prefix + "_unknown"
        unknown_body = request(unknown, unknown_key)
        doc = {k: v for k, v in unknown_body.items() if k != "key"}
        doc.update(additional_items=[], refund_quote=None)
        digest = hashlib.sha256(
            json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        db(
            "INSERT INTO public.aftercare_operations VALUES($1,$2,$3,$4,'uncertain',NULL,$5,now())",
            [unknown_key, digest, unknown, unknown_native["id"], json.dumps(doc)],
        )
        call(unknown_body, status=409)
        call(request(unknown, prefix + "_must_not_bypass"), status=409)
        with tempfile.TemporaryDirectory(prefix="unknown-client-") as folder:
            adapter = Commerce(Store(Path(folder)), url=BASES[0].rsplit("/", 1)[0], token=TOKEN)
            local = {
                "id": unknown,
                "customer_id": "C001",
                "currency": "CNY",
                "items": [
                    {
                        "id": "MAIN",
                        "name": "Acceptance cable",
                        "price_cents": 4900,
                        "quantity": 3,
                        "serviced": 0,
                    },
                    {"id": "GIFT", "name": "Gift", "price_cents": 0, "quantity": 1, "serviced": 0},
                ],
            }
            receipt = {
                "run_id": unknown_key.removeprefix("return:"),
                "item_id": "MAIN",
                "quantity": 1,
                "action": "return",
                "amount_cents": 4900,
            }
            assert adapter.submit(receipt, local)["status"] == "uncertain" and count(unknown_key) == 0
            # Test-only maintenance attestation: original key/hash retained after proving absence.
            db(
                "UPDATE public.aftercare_operations SET state='confirmed_absent',updated_at=now() WHERE operation_key=$1",
                [unknown_key],
            )
            assert adapter.submit(receipt, local)["status"] == "requested" and count(unknown_key) == 1
        passed(
            "unknown absence does not resubmit; original key resumes only after explicit absence attestation"
        )
        # Real native commit, then inject a bridge acknowledgement-record failure in this test DB only.
        crash, crash_native = order("crash")
        crash_key = "verification_crash_" + prefix
        trigger = "CREATE OR REPLACE FUNCTION public.verification_fail_ack() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.operation_key LIKE 'verification_crash_%' AND NEW.state='requested' THEN RAISE EXCEPTION 'Injected bridge acknowledgement failure'; END IF; RETURN NEW; END $$; CREATE TRIGGER verification_fail_ack BEFORE UPDATE ON public.aftercare_operations FOR EACH ROW EXECUTE FUNCTION public.verification_fail_ack();"
        db(trigger)
        with tempfile.TemporaryDirectory(prefix="bridge-client-") as folder:
            store = Store(Path(folder))
            adapter = Commerce(store, url=BASES[0].rsplit("/", 1)[0], token=TOKEN)
            receipt = {
                "run_id": crash_key.removeprefix("return:"),
                "item_id": "MAIN",
                "quantity": 1,
                "action": "return",
                "amount_cents": 4900,
            }
            # Adapter's stable key always has return: prefix.
            receipt["run_id"] = crash_key
            stable = "return:" + crash_key
            db(
                "DROP TRIGGER verification_fail_ack ON public.aftercare_operations; CREATE OR REPLACE FUNCTION public.verification_fail_ack() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.operation_key LIKE 'return:verification_crash_%' AND NEW.state='requested' THEN RAISE EXCEPTION 'Injected bridge acknowledgement failure'; END IF; RETURN NEW; END $$; CREATE TRIGGER verification_fail_ack BEFORE UPDATE ON public.aftercare_operations FOR EACH ROW EXECUTE FUNCTION public.verification_fail_ack();"
            )
            local_order = {
                "id": crash,
                "customer_id": "C001",
                "currency": "CNY",
                "items": [
                    {
                        "id": "MAIN",
                        "name": "Acceptance cable",
                        "price_cents": 4900,
                        "quantity": 3,
                        "serviced": 1,
                    },
                    {"id": "GIFT", "name": "Gift", "price_cents": 0, "quantity": 1, "serviced": 0},
                ],
            }
            # Existing external order baseline is zero historical; local service's operation row accounts for this in-flight one.
            with store.connect() as d:
                d.execute(
                    "INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?)",
                    ("local_ack", receipt["run_id"], "C001", crash, "MAIN", "return", 1, 4900, "2026-12-01"),
                )
            uncertain = adapter.submit(receipt, local_order)
            assert uncertain["status"] == "uncertain" and count(stable) == 1, uncertain
            original = call(params={"operation_key": stable})["result"]["id"]
            db(
                "DROP TRIGGER verification_fail_ack ON public.aftercare_operations; DROP FUNCTION public.verification_fail_ack();"
            )
            subprocess.run(
                [DOCKER, "restart", "aftercare-verification-medusa-1"],
                check=True,
                capture_output=True,
                timeout=60,
            )

            def offline(req):
                return httpx.Response(503, json={"error": "simulated reconciliation outage"})

            with httpx.Client(transport=httpx.MockTransport(offline)) as client:
                reopened = Commerce(
                    Store(Path(folder)), url=BASES[1].rsplit("/", 1)[0], token=TOKEN, client=client
                )
                assert reopened.submit(receipt, local_order)["status"] == "uncertain" and count(stable) == 1
            reopened = Commerce(Store(Path(folder)), url=BASES[1].rsplit("/", 1)[0], token=TOKEN)
            final = reopened.submit(receipt, local_order)
            assert final["status"] == "requested" and final["backend_id"] == original and count(stable) == 1
            passed(
                "native committed / operation ack failed / bridge restart / client restart / outage recovery",
                native_return_id=original,
                native_count=1,
                outage="MockTransport 503; native creation and restart real",
            )
        print("Report:", output, flush=True)
    except Exception as exc:
        results.append({"test": "uncompleted acceptance step", "passed": False, "error": str(exc)})
        save()
        raise
    finally:
        try:
            db(
                "DROP TRIGGER IF EXISTS verification_fail_ack ON public.aftercare_operations; DROP FUNCTION IF EXISTS public.verification_fail_ack();"
            )
        except Exception:
            pass


if __name__ == "__main__":
    main()
