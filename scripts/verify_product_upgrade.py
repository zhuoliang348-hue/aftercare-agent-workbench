"""Offline Phase 1 API checks. Run with python -B scripts/verify_product_upgrade.py."""

import base64
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(AGENT_MODE="demo", COMMERCE_URL="", COMMERCE_BRIDGE_TOKEN="")

from fastapi.testclient import TestClient
import httpx

from app.agents import Agents
from app.config import Settings
from app.main import create_app
from app.models import Plan
from app.store import Store
from scripts.verify_strategies import return_model

SUMMARY_FIELDS = {
    "order_id",
    "item_name",
    "action",
    "estimated_amount_cents",
    "currency",
    "receipt_id",
    "review_status",
    "customer_confirmed",
    "effective_strategy",
    "risk_level",
    "risk_tags",
    "message_count",
    "attachment_count",
    "latest_staff_reply",
}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZ1kAAAAASUVORK5CYII="
)
PDF = b"%PDF-1.4\n%%EOF\n"


def headers(workspace="customer"):
    return {"X-Workspace": workspace}


def expect(response, status=200):
    assert response.status_code == status, (response.url, response.status_code, response.text)
    return response.json()


def start(client, message, order_id=None, strategy="adaptive"):
    run = expect(
        client.post(
            "/api/runs",
            headers=headers(),
            json={
                "message": message,
                "order_id": order_id,
                "strategy": strategy,
            },
        ),
        201,
    )
    assert run["total_model_calls"] == 0
    return run


def sign_in(client, username, credentials):
    result = client.post("/api/auth/login", json={"username": username, "password": credentials[username]})
    role = expect(result)["role"]
    for cookie in result.headers.get_list("set-cookie"):
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    probe = expect(client.get("/api/auth/session", params={"workspace": role}))
    assert probe["authenticated"] and probe["user"]["username"] == username and probe["workspace"] == role


def verify(directory):
    app = create_app(
        Settings(
            data_dir=directory,
            mode="demo",
            auth_required=True,
            staff_review_required=True,
        )
    )
    with TestClient(app) as buyer:
        # Start a single lifespan and keep independent cookie jars.
        staff, other = TestClient(app), TestClient(app)
        try:
            verify_clients(app, directory, buyer, staff, other)
        finally:
            staff.close()
            other.close()


def verify_clients(app, directory, buyer, staff, other):
    anonymous = expect(buyer.get("/api/auth/session", params={"workspace": "customer"}))
    assert anonymous == {"authenticated": False, "user": None, "auth_required": True}
    expect(buyer.get("/api/auth/me", headers=headers()), 401)
    expect(buyer.get("/api/runs", headers=headers()), 401)
    credentials = dict(
        line.split("\t")[:2]
        for line in (directory / "local-accounts.txt").read_text(encoding="utf-8").splitlines()
    )
    sign_in(buyer, "customer", credentials)
    sign_in(staff, "support", credentials)
    sign_in(staff, "admin", credentials)
    sign_in(other, "customer2", credentials)
    assert not expect(buyer.get("/api/auth/session", params={"workspace": "admin"}))["authenticated"]
    expect(buyer.get("/api/auth/me", headers=headers("admin")), 401)
    assert expect(staff.get("/api/auth/session", params={"workspace": "support"}))["authenticated"]
    print(
        "PASS session probe: anonymous 200, valid roles 200, workspace isolation, protected 401, cookie flags"
    )

    for question, order_id, strategy, basis in (
        ("七天无理由退货运费谁承担？", None, "adaptive", "CN20"),
        ("定制商品有质量问题怎么退？", None, "multi", "P03"),
        ("拆封的卫生用品怎么处理？", "O1006", "self_check", "P04"),
        ("退款流程一般多久？", None, "single", "CN14"),
        ("无理由换货有什么规则？", None, "adaptive", "P08"),
    ):
        run = start(buyer, question, order_id, strategy)
        assert run["status"] == "completed" and run["effective_strategy"] == "single", run
        assert not run["plan"]["order_id"] and not run["receipt"] and not run["approval_token"]
        policies = run["assessment"]["policies"]
        assert 1 <= len(policies) <= 3 and basis in {policy["id"] for policy in policies}, policies
        assert "订单号" not in run["response"] and "O1001" not in run["response"]
        expect(buyer.post(f"/api/runs/{run['id']}/messages", headers=headers(), json={"body": "补充"}), 409)
    for application in ("我想申请退货", "请帮我换货", "请取消这笔订单"):
        missing = start(buyer, application)
        assert missing["status"] == "needs_input" and missing["effective_strategy"] == "clarify", missing
        assert "订单号" in missing["response"]
    missing_order_status = start(buyer, "查询我的订单状态")
    assert missing_order_status["status"] == "needs_input"
    ordered = start(buyer, "查询O1001订单状态，不退货")
    assert (
        ordered["status"] == "completed"
        and "已签收" in ordered["response"]
        and ordered["plan"]["order_id"] == "O1001"
    )
    print(
        "PASS policy inquiry: five consultation scenarios, write requests still clarify, known-order status query"
    )

    catalog = expect(buyer.get("/api/orders", headers=headers()))
    other_orders = expect(other.get("/api/orders", headers=headers()))
    all_orders = {order["id"]: order for order in catalog + other_orders}
    assert set(all_orders) == {*(f"O100{i}" for i in range(1, 7)), "O9001"}
    dates = [datetime.fromisoformat(order["display_time"]) for order in all_orders.values()]
    assert len(set(dates)) == 7
    for order in all_orders.values():
        assert order["total_cents"] == sum(item["price_cents"] * item["quantity"] for item in order["items"])
        assert order["remaining_quantity"] == sum(item["quantity"] for item in order["items"])
        assert all(
            item["category"] and item["sku_spec"] and item["service_badges"] for item in order["items"]
        )
    assert "定制品·质量可售后" in all_orders["O1004"]["items"][0]["service_badges"]
    assert "拆封需核验" in all_orders["O1006"]["items"][0]["service_badges"]
    with app.state.service.store.connect() as db:
        db.execute("UPDATE order_timestamps SET created_at='2020-09-01T00:00:00Z' WHERE order_id='O9001'")
    assert Store(directory).order("C002", "O9001")["display_time"] == "2020-09-01T00:00:00Z"
    print(
        "PASS order metadata: seven distinct timestamps, preserved legacy timestamp, totals and item display fields"
    )

    case = start(buyer, "I1001 机械键盘出现质量故障，申请退货 1 件。", "O1001")
    ordinary = start(buyer, "I1002 数据线不想要，申请退货 1 件。", "O1001")
    assert case["status"] == ordinary["status"] == "awaiting_approval", (case, ordinary)
    run_url = f"/api/runs/{case['id']}"
    desk_url = f"/api/desk/{case['id']}"
    buyer_reply = run_url + "/messages"
    confirm = expect(
        buyer.post(
            run_url + "/resume",
            headers=headers(),
            json={
                "revision": case["revision"],
                "approve": True,
                "approval_token": case["approval_token"],
            },
        )
    )
    expect(buyer.post(f"/api/runs/{ordinary['id']}/handoff", headers=headers()))
    expect(other.post(buyer_reply, headers=headers(), json={"body": "他人的工单"}), 404)
    expect(staff.post(buyer_reply, headers=headers("support"), json={"body": "客服不能代写"}), 403)
    expect(buyer.post(desk_url + "/reply", headers=headers(), json={"body": "买家不能使用客服接口"}), 403)
    for invalid_body in ("   ", "文" * 2001):
        expect(buyer.post(buyer_reply, headers=headers(), json={"body": invalid_body}), 422)
    note = expect(buyer.post(buyer_reply, headers=headers(), json={"body": "  开机已有故障。  "}))
    assert note["case_messages"][0]["body"] == "开机已有故障。" and note["updated_at"] > confirm["updated_at"]
    assert note["case_messages"][0]["sender_role"] == "customer"
    response = expect(
        staff.post(desk_url + "/reply", headers=headers("support"), json={"body": "  请补充故障照片。  "})
    )
    again = expect(buyer.get(run_url, headers=headers()))
    assert response["case_messages"] == again["case_messages"]
    assert [entry["sender_role"] for entry in again["case_messages"]] == ["customer", "support"]
    assert again["message_count"] == 2 and again["latest_staff_reply"]["body"] == "请补充故障照片。"
    assert again["approval_token"] == case["approval_token"] and again["receipt"] is None
    assert again["review"]["updated_at"] > confirm["review"]["updated_at"]
    assert again["review"]["confirmed_revision"] == case["revision"] and again["review"]["customer_confirmed"]
    assert [(event["actor"], event["kind"], event["title"]) for event in again["events"][-2:]] == [
        ("用户", "message", "补充留言"),
        ("客服", "staff_reply", "客服回复"),
    ]
    metrics = expect(staff.get("/api/metrics", headers=headers("admin")))
    assert {audit["action"] for audit in metrics["audit"] if audit["target"] == case["id"]} >= {
        "message",
        "staff_reply",
    }
    for workspace in ("support", "admin"):
        templates = expect(staff.get("/api/desk/quick-replies", headers=headers(workspace)))
        assert len(templates) == 6 and all(
            template.keys() >= {"title", "category", "body"} for template in templates
        )
    expect(buyer.get("/api/desk/quick-replies", headers=headers()), 403)
    print(
        "PASS messages: buyer/staff round trip, trimmed/validated body, role isolation, audit and unchanged approval"
    )

    assets = {}
    for filename, data in (("photo.png", PNG), ("receipt.pdf", PDF)):
        assets[filename] = expect(
            buyer.post(
                "/api/attachments",
                params={"run_id": case["id"], "filename": filename},
                headers=headers(),
                content=data,
            ),
            201,
        )["id"]
    image_url = "/api/attachments/" + assets["photo.png"]
    preview = buyer.get(image_url, params={"inline": "1", "workspace": "customer"})
    assert preview.status_code == 200 and preview.content == PNG
    assert preview.headers["content-type"] == "image/png"
    assert preview.headers["content-disposition"].startswith("inline")
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.headers["cache-control"] == "private, no-store"
    assert preview.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert buyer.get(image_url, headers=headers()).headers["content-disposition"].startswith("attachment")
    pdf = buyer.get("/api/attachments/" + assets["receipt.pdf"], params={"inline": "1"}, headers=headers())
    assert pdf.status_code == 200 and pdf.headers["content-disposition"].startswith("attachment")
    assert staff.get(image_url, params={"inline": "1"}, headers=headers("support")).status_code == 200
    expect(other.get(image_url, params={"inline": "1"}, headers=headers()), 404)
    private = start(buyer, "I1002 数据线不想要，申请退货 1 件。", "O1001")
    private_id = expect(
        buyer.post(
            "/api/attachments",
            params={"run_id": private["id"], "filename": "private.png"},
            headers=headers(),
            content=PNG,
        ),
        201,
    )["id"]
    expect(staff.get(f"/api/attachments/{private_id}", headers=headers("support")), 404)
    print(
        "PASS attachments: PNG inline with security headers, PDF forced download, buyer/staff access verified"
    )

    customer_list = expect(buyer.get("/api/runs", headers=headers()))
    desk = expect(staff.get("/api/desk", headers=headers("support")))
    assert all(row.keys() >= SUMMARY_FIELDS for row in customer_list + desk)
    for rows in (customer_list, desk):
        row = next(row for row in rows if row["id"] == case["id"])
        assert (row["order_id"], row["item_name"], row["estimated_amount_cents"]) == (
            "O1001",
            "机械键盘",
            39900,
        )
        assert row["receipt_id"] is None and row["review_status"] == "pending" and row["customer_confirmed"]
        assert row["risk_level"] == "high" and "质量核验" in row["risk_tags"]
        assert (row["message_count"], row["attachment_count"], row["latest_staff_reply"]) == (
            2,
            2,
            again["latest_staff_reply"],
        )
    assert {row["id"] for row in desk} >= {case["id"], ordinary["id"]}
    high = expect(
        staff.get("/api/desk", params={"risk": "high", "status": "pending"}, headers=headers("support"))
    )
    assert {row["id"] for row in high} == {case["id"]}
    assert (
        expect(
            staff.get("/api/desk", params={"risk": "high", "status": "claimed"}, headers=headers("support"))
        )
        == []
    )
    print("PASS summaries: pending estimates, counts and replies on both lists, combined risk/status filters")

    all_policies = expect(buyer.get("/api/policies", headers=headers()))
    assert {p["category"] for p in all_policies["items"]} == {"store_rule", "law_reference"}
    assert all(p["category_label"] and p["source_label"] for p in all_policies["items"])
    for category, expected_prefix in (("law_reference", "CN"), ("store_rule", "P")):
        items = expect(
            buyer.get("/api/policies", params={"q": "定制", "category": category}, headers=headers())
        )["items"]
        assert items and all(policy["id"].startswith(expected_prefix) for policy in items)
    assert expect(buyer.get("/api/policies", params={"q": "不存在的条目"}, headers=headers()))["items"] == []
    print("PASS policy library: categories, source labels, combined keyword/category filters")


def verify_budget_recovery(directory):
    settings = Settings(
        data_dir=directory, mode="llm", model="offline", api_key="offline",
        max_calls=2, team_max_calls=7, auth_required=True, staff_review_required=True,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        svc = app.state.service
        svc.agents.client.close()
        requests = []

        def mock_model(request):
            requests.append(request)
            if b"budget-fixture" in request.content:
                return httpx.Response(503)
            return return_model(request)

        svc.agents.client = httpx.Client(transport=httpx.MockTransport(mock_model))
        credentials = dict(
            line.split("\t")[:2]
            for line in (directory / "local-accounts.txt").read_text(encoding="utf-8").splitlines()
        )
        for role in ("customer", "support", "admin"):
            sign_in(client, role, credentials)

        def exhaust():
            run = expect(client.post("/api/runs", headers=headers(), json={
                "message": "budget-fixture O1001 的 USB-C 数据线申请退货 1 件。",
                "order_id": "O1001", "strategy": "multi", "simulate_timeout": True,
            }), 201)
            endpoint = f"/api/runs/{run['id']}"
            for count in range(1, settings.team_max_calls):
                assert run["model_calls"] == count and run["can_retry"] and not run["budget_exhausted"], run
                run = expect(client.post(endpoint + "/retry", headers=headers()))
            assert run["status"] == "retryable" and run["model_calls"] == run["call_limit"] == 7
            assert run["simulate_timeout"] and run["budget_exhausted"] and not run["can_retry"]
            before_retry = len(requests)
            expect(client.post(endpoint + "/retry", headers=headers()), 409)
            assert len(requests) == before_retry
            expect(client.post(endpoint + "/handoff", headers=headers()))
            return run, endpoint, f"/api/desk/{run['id']}"

        original_order = svc.store.order("C001", "O1001")
        with patch.object(svc.commerce, "submit", wraps=svc.commerce.submit) as submit:
            rejected, _, desk = exhaust()
            expect(client.post(desk + "/claim", headers=headers("support"), json={"revision": 1}))
            expect(client.post(desk + "/reject", headers=headers("admin"), json={"revision": 1}), 409)
            expect(client.post(desk + "/approve", headers=headers("support"), json={"revision": 1}), 409)
            final = expect(client.post(desk + "/reject", headers=headers("support"), json={
                "revision": 1, "note": "已和客户线下核实",
            }))
            assert final["status"] == final["review"]["status"] == "rejected"
            assert not final["receipt"] and not final["commerce"] and not final["can_retry"]
            assert final["events"][-1]["title"] == "客服拒绝未执行申请"
            assert svc.store.order("C001", "O1001") == original_order and not svc.store.receipts("C001")
            assert any(row["target"] == rejected["id"] and row["action"] == "rejected"
                       for row in svc.ops.metrics()["audit"])
            submit.assert_not_called()

            run, endpoint, desk = exhaust()
            revised = expect(client.post(desk + "/revise", headers=headers("support"), json={
                "revision": 1, "message": "O1001 的 USB-C 数据线不想要，申请退货 1 件。",
            }))
            assert revised["id"] == run["id"] and revised["revision"] == 2
            assert revised["status"] == "awaiting_approval" and revised["approval_token"]
            assert revised["model_calls"] == 7 and revised["total_model_calls"] == 14
            assert revised["simulate_timeout"] and not revised["budget_exhausted"] and not revised["can_retry"]
            assert not revised["review"]["customer_confirmed"] and revised["next_nodes"] == ["approval"]
            fields = {"revision": 2, "approval_token": revised["approval_token"]}
            expect(client.post(desk + "/reject", headers=headers("support"), json=fields), 409)
            expect(client.post(endpoint + "/resume", headers=headers(), json={**fields, "approve": True}))
            expect(client.post(desk + "/approve", headers=headers("support"), json={**fields, "revision": 1}), 409)
            expect(client.post(desk + "/approve", headers=headers("support"), json={**fields, "approval_token": "old"}), 409)
            timed_out = expect(client.post(desk + "/approve", headers=headers("support"), json=fields))
            assert timed_out["status"] == "retryable" and timed_out["execution"]["recovery_required"]
            assert timed_out["model_calls"] == 7 and timed_out["can_retry"] and not timed_out["budget_exhausted"]
            expect(client.post(desk + "/reject", headers=headers("support"), json=fields), 409)
            completed = expect(client.post(endpoint + "/retry", headers=headers()))
            assert completed["status"] == "completed" and completed["receipt"]["id"] == timed_out["receipt"]["id"]
            assert len(svc.store.receipts("C001")) == 1

        with patch.object(svc.agents, "plan", return_value=Plan(action="handoff")):
            handoff = expect(client.post("/api/runs", headers=headers(), json={
                "message": "请人工处理这笔退货。", "strategy": "adaptive",
            }), 201)
        assert handoff["status"] == "handoff" and handoff["review"]["status"] == "pending"
        closed = expect(client.post(f"/api/desk/{handoff['id']}/reject", headers=headers("support"), json={
            "revision": 1,
        }))
        assert closed["status"] == closed["review"]["status"] == "rejected" and not closed["receipt"]
    print("PASS budget exhaustion: blocked public retry, authorized manual rejection, v2 budget reset, approval gates and idempotent timeout at the exact cap")


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory(prefix="aftercare-product-") as folder,
        patch.object(Agents, "ask", side_effect=AssertionError("This verification must not call a model")),
    ):
        verify(Path(folder))
    print("PASS Phase 1 offline product upgrade; model calls: 0")
    with tempfile.TemporaryDirectory(prefix="aftercare-budget-") as folder:
        verify_budget_recovery(Path(folder))
