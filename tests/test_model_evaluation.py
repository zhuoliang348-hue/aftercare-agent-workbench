import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.model_cases import CASE_BY_ID
from app.model_evaluation import CallBudget, ModelEvaluations, check_row, write_json


def model_client(item_id="I1002"):
    def handler(request):
        body = json.loads(request.content)
        has_observation = any(m["role"] == "tool" for m in body["messages"])
        name = "submit_plan" if has_observation else "get_order"
        arguments = (
            {
                "action": "return",
                "order_id": "O1001",
                "item_id": item_id,
                "quantity": 1,
                "reason": "change_mind",
            }
            if has_observation
            else {"order_id": "O1001"}
        )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": name,
                                    "type": "function",
                                    "function": {"name": name, "arguments": json.dumps(arguments)},
                                }
                            ],
                        }
                    }
                ],
                "usage": {"total_tokens": 120},
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def settings(path):
    return Settings(path, mode="llm", model="test-model", api_key="never-expose-this-key")


def test_live_judge_checks_plan_and_business_not_only_status(tmp_path):
    budget = CallBudget(4)
    good = check_row(settings(tmp_path), CASE_BY_ID["colloquial"], budget, model_client())
    assert good["passed"] and good["status"] == "completed"
    wrong = check_row(settings(tmp_path), CASE_BY_ID["colloquial"], budget, model_client("I1001"))
    assert not wrong["passed"]
    assert "plan.item_id" in wrong["failures"]
    assert wrong["status"] == "awaiting_approval"
    assert not any(e["kind"] == "commit" for e in wrong["events"])
    assert not (tmp_path / "business.sqlite3").exists()


def test_call_budget_is_shared_across_cases_and_reports_are_persistent(tmp_path):
    def runner(config, case, budget, strategy="single"):
        return check_row(config, case, budget, model_client(), strategy=strategy)

    manager = ModelEvaluations(settings(tmp_path), runner)
    manager.start(["colloquial", "negation"], max_calls=3, strategy="single")
    manager.thread.join(15)
    result = manager.view()
    assert not result["running"]
    assert result["job"]["calls_reserved"] == 3
    assert result["job"]["summary"]["model_calls"] == 3
    assert result["job"]["summary"]["passed"] == 1
    assert result["job"]["cases"][1]["status"] == "retryable"
    restored = ModelEvaluations(settings(tmp_path)).view()
    assert restored["job"]["id"] == result["job"]["id"]
    assert "never-expose-this-key" not in json.dumps(restored)


def fake_row(case):
    return {
        "id": case["id"],
        "status": "completed",
        "passed": True,
        "understanding_passed": True,
        "model_calls": 1,
        "usage": {"total_tokens": 10},
        "latency_ms": 1,
    }


def test_cancel_stops_following_cases_and_prevents_overlapping_jobs(tmp_path):
    entered, released = threading.Event(), threading.Event()
    calls = []

    def runner(config, case, budget, strategy="single"):
        budget.reserve()
        calls.append(case["id"])
        entered.set()
        assert released.wait(5)
        return fake_row(case)

    manager = ModelEvaluations(settings(tmp_path), runner)
    result = manager.start(["colloquial", "negation"], 4)
    assert entered.wait(2)
    with pytest.raises(ValueError, match="已有"):
        manager.start(["colloquial"], 4)
    manager.cancel(result["job"]["id"])
    released.set()
    manager.thread.join(5)
    assert manager.view()["job"]["status"] == "cancelled"
    assert calls == ["colloquial"]
    assert manager.view()["job"]["summary"]["completed"] == 1


def test_restart_marks_job_interrupted_without_replaying_paid_requests(tmp_path):
    directory = tmp_path / "model-evaluations"
    job_id = "eval_0123456789abcdef"
    write_json(directory / "latest.json", {"id": job_id})
    write_json(
        directory / f"{job_id}.json",
        {"id": job_id, "status": "running", "cases": [], "case_ids": ["colloquial"], "calls_reserved": 1},
    )
    manager = ModelEvaluations(settings(tmp_path), lambda *_: pytest.fail("must not run"))
    assert manager.view()["job"]["status"] == "interrupted"
    assert manager.thread is None
    assert manager.read(job_id)["status"] == "interrupted"


def test_live_evaluation_api_validation_and_report_download(tmp_path):
    with TestClient(create_app(settings(tmp_path))) as client:
        manager = client.app.state.model_evaluations

        def runner(config, case, budget, strategy="single"):
            budget.reserve()
            return fake_row(case)

        manager.runner = runner
        assert client.get("/api/model-evaluations").json()["available"]
        assert client.post("/api/model-evaluations", json={"case_ids": ["unknown"]}).status_code == 409
        assert (
            client.post(
                "/api/model-evaluations", json={"case_ids": ["colloquial"], "max_calls": True}
            ).status_code
            == 422
        )
        response = client.post("/api/model-evaluations", json={"case_ids": ["colloquial"], "max_calls": 2})
        assert response.status_code == 202
        manager.thread.join(5)
        job_id = response.json()["job"]["id"]
        report = client.get(f"/api/model-evaluations/{job_id}/report")
        assert report.status_code == 200 and report.json()["summary"]["passed"] == 1
        assert "attachment" in report.headers["content-disposition"]
        assert "never-expose-this-key" not in report.text
        assert client.get("/api/model-evaluations/invalid/report").status_code == 404


def test_live_evaluation_cannot_silently_use_demo_mode(tmp_path):
    with TestClient(create_app(Settings(tmp_path))) as client:
        assert not client.get("/api/model-evaluations").json()["available"]
        response = client.post("/api/model-evaluations", json={"case_ids": ["colloquial"]})
        assert response.status_code == 409


def test_public_strategy_choices_and_defaults_are_consistent(tmp_path):
    with TestClient(create_app(Settings(tmp_path))) as client:
        schemas = client.get("/openapi.json").json()["components"]["schemas"]
        for model in ("CreateRun", "ModelEvaluationRequest"):
            strategy = schemas[model]["properties"]["strategy"]
            assert set(strategy["enum"]) == {"single", "multi"}
            assert strategy["default"] == "multi"
        assert schemas["ModelEvaluationRequest"]["properties"]["max_calls"]["default"] == 64
        for path, payload in (
            ("/api/runs", {"message": "查询订单", "strategy": "unavailable"}),
            ("/api/model-evaluations", {"case_ids": ["colloquial"], "strategy": "unavailable"}),
        ):
            assert client.post(path, json=payload).status_code == 422
