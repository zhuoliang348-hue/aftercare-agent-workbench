from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain import StalePlan, commit_operation
from app.main import create_app
from app.models import CreateRun, Plan, ResumeRun
from app.workflow import Aftercare


@pytest.fixture
def service(tmp_path):
    svc = Aftercare(Settings(tmp_path))
    yield svc
    svc.close()


def start_return(service, **kwargs):
    return service.start(
        "C001", CreateRun(message="买错了，退货 I1002 数量 1，其他商品保留", order_id="O1001", **kwargs)
    )


def approve(service, run):
    return service.resume("C001", run["id"], ResumeRun(approve=True, approval_token=run["approval_token"]))


def test_partial_return_requires_bound_approval(service):
    run = start_return(service)
    assert run["status"] == "awaiting_approval"
    assert service.store.receipts("C001") == []
    with pytest.raises(ValueError):
        service.resume("C001", run["id"], ResumeRun(approve=True, approval_token="forged"))
    result = approve(service, run)
    assert result["status"] == "completed"
    assert result["receipt"]["amount_cents"] == 4900
    order = service.store.order("C001", "O1001")
    assert [(i["id"], i["serviced"]) for i in order["items"]] == [("I1001", 0), ("I1002", 1)]


def test_reject_confirmation_has_no_side_effect(service):
    run = start_return(service)
    result = service.resume("C001", run["id"], ResumeRun(approve=False, approval_token=run["approval_token"]))
    assert result["status"] == "cancelled"
    assert service.store.receipts("C001") == []


def test_persisted_approval_and_post_commit_timeout(tmp_path):
    settings = Settings(tmp_path)
    service = Aftercare(settings)
    run = start_return(service, simulate_timeout=True)
    service.close()
    service = Aftercare(settings)
    result = approve(service, run)
    assert result["status"] == "retryable"
    receipt_id = result["receipt"]["id"]
    service.close()
    service = Aftercare(settings)
    result = service.retry("C001", run["id"])
    assert result["status"] == "completed"
    assert result["receipt"]["id"] == receipt_id
    assert len(service.store.receipts("C001")) == 1
    assert service.store.order("C001", "O1001")["items"][1]["serviced"] == 1
    service.close()


def test_stale_confirmation_cannot_overwrite_new_order(service):
    first = start_return(service)
    second = start_return(service)
    assert approve(service, first)["status"] == "completed"
    assert approve(service, second)["status"] == "stale"
    assert len(service.store.receipts("C001")) == 1


def test_clarification_and_policy_exception(service):
    run = service.start("C001", CreateRun(message="申请退货", order_id="O1004", strategy="multi"))
    assert run["status"] == "needs_input"
    run = service.resume("C001", run["id"], ResumeRun(message="杯子损坏，有质量问题"))
    assert run["status"] == "awaiting_approval"
    assert run["team"]["policy"]["decision"] == "eligible"
    assert "P03" in [p["id"] for p in run["assessment"]["policies"]]
    assert approve(service, run)["status"] == "completed"


def test_builtin_cancel_example_requires_confirmation(service):
    run = service.start("C001", CreateRun(message="请取消这笔待发货订单。", order_id="O1002"))
    assert run["status"] == "awaiting_approval"
    assert run["plan"]["action"] == "cancel"
    assert run["assessment"]["amount_cents"] == 15900
    assert service.store.order("C001", "O1002")["status"] == "pending"
    assert not service.store.receipts("C001")


def test_customer_scope_and_api_contract(tmp_path):
    with TestClient(create_app(Settings(tmp_path))) as client:
        assert client.get("/api/health").status_code == 200
        orders = client.get("/api/orders").json()
        assert "O9001" not in [o["id"] for o in orders]
        request = client.post("/api/runs", json={"message": "不喜欢，退货 I1002 数量 1", "order_id": "O1001"})
        assert request.status_code == 201
        run = request.json()
        assert client.get(f"/api/runs/{run['id']}", headers={"X-Customer-ID": "C002"}).status_code == 404
        assert client.post(f"/api/runs/{run['id']}/resume", json={"approve": True}).status_code == 409
        assert client.post(f"/api/runs/{run['id']}/resume", json={"approve": "true"}).status_code == 422
        result = client.post(
            f"/api/runs/{run['id']}/resume", json={"approve": True, "approval_token": run["approval_token"]}
        )
        assert result.json()["status"] == "completed"
        assert client.get("/").status_code == 200
        assert "api_key" not in client.get("/api/config").text.lower()


def test_concurrent_duplicate_writes_share_one_receipt(service):
    run = start_return(service)
    plan = Plan.model_validate(run["plan"])
    with ThreadPoolExecutor(max_workers=6) as pool:
        receipts = list(
            pool.map(lambda _: commit_operation(service.store, "C001", run["id"], plan, 0)[0], range(12))
        )
    assert len({r["id"] for r in receipts}) == 1
    assert len(service.store.receipts("C001")) == 1
    assert service.store.order("C001", "O1001")["items"][1]["serviced"] == 1


def test_racing_distinct_runs_cannot_overconsume(service):
    first = start_return(service)
    second = start_return(service)
    plan = Plan.model_validate(first["plan"])

    def commit(run):
        try:
            return commit_operation(service.store, "C001", run["id"], plan, 0)
        except StalePlan:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(commit, [first, second]))
    assert sum(r is not None for r in results) == 1
    assert len(service.store.receipts("C001")) == 1


def test_strategy_changes_routing_not_authorization(service):
    run = service.start("C001", CreateRun(message="商品损坏，申请退货", order_id="O1004", strategy="single"))
    assert run["status"] == "awaiting_approval"
    assert run["team"] == {}
    assert approve(service, run)["status"] == "completed"


def test_saved_task_with_unsupported_strategy_keeps_record_but_cannot_resume(service):
    run = start_return(service, strategy="single")
    with service.store.connect() as db:
        db.execute("UPDATE runs SET strategy='archived' WHERE id=?", (run["id"],))
    record = service.store.run(run["id"], "C001")
    view = service.view(run["id"], "C001")
    assert view["read_only"] and view["plan"] == run["plan"]
    assert view["approval_token"] is None
    with pytest.raises(ValueError, match="仅供查看"):
        approve(service, run)
    with pytest.raises(ValueError, match="仅供查看"):
        service.retry("C001", run["id"])
    assert service.store.run(run["id"], "C001") == record
    assert not service.store.receipts("C001")


def test_llm_configuration_failure_never_falls_back_to_demo(tmp_path):
    service = Aftercare(Settings(tmp_path, mode="llm"))
    run = start_return(service)
    assert run["mode"] == "llm" and run["status"] == "retryable"
    assert "尚未配置" in run["response"]
    assert service.store.receipts("C001") == []
    service.close()


def test_multi_item_clarification_can_select_one_item(service):
    run = service.start("C001", CreateRun(message="买错了，键盘和数据线都申请退货", order_id="O1001"))
    assert run["status"] == "needs_input"
    run = service.resume("C001", run["id"], ResumeRun(message="这次只退 I1002，数量 2"))
    assert run["status"] == "awaiting_approval"
    assert run["plan"]["quantity"] == 2
    assert approve(service, run)["receipt"]["amount_cents"] == 9800
