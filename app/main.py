import json
import mimetypes
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .attachments import install_attachments
from .config import Settings
from .console import install_console
from .customer_lists import install as install_customer_lists
from .customer_lists import records as customer_records
from .jobs import Jobs, install_jobs
from .model_evaluation import ModelEvaluations
from .models import CaseMessage, CreateRun, ModelEvaluationRequest, ResumeRun
from .order_datasets import install_order_datasets
from .policies import POLICY_VERSION, filter_policies
from .policy_library import router as policy_router
from .prompts import PROMPT_VERSION
from .public_evaluation import router as public_router
from .settlement_demo import install as install_settlement_demo
from .team import TEAM_VERSION
from .workflow import Aftercare

mimetypes.add_type("image/svg+xml", ".svg")
STATIC = Path(__file__).parent / "static"


def create_app(settings=None):
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        app.state.service = Aftercare(settings)
        if settings.auth_required:
            app.state.service.ops.bootstrap()
        app.state.eval_lock = threading.Lock()
        app.state.eval_running = False
        app.state.model_evaluations = ModelEvaluations(settings)
        app.state.jobs = Jobs(app.state.service)
        yield
        app.state.jobs.close()
        app.state.model_evaluations.close()
        app.state.service.close()

    app = FastAPI(title="Aftercare Lab · 售后协作台", version="0.2.0", lifespan=lifespan)
    install_console(app, settings)
    install_attachments(app)
    install_order_datasets(app)
    install_settlement_demo(app)
    app.include_router(policy_router)
    app.include_router(public_router)

    def customer(request: Request, x_customer_id: str = Header(default="C001")):
        if settings.auth_required:
            return request.state.user["customer_id"]
        # Explicit demo identity, not production authentication.
        if x_customer_id not in ("C001", "C002"):
            raise HTTPException(403, "无效的演示客户")
        return x_customer_id

    def service():
        return app.state.service

    install_jobs(app, customer, service)
    install_customer_lists(app, customer, service)

    def guarded(call):
        try:
            return call()
        except KeyError:
            raise HTTPException(404, "当前客户未找到该任务") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/health")
    def health():
        return {"status": "ok", "mode": settings.mode, "version": "0.2.0"}

    @app.get("/api/config")
    def config():
        return {
            "mode": settings.mode,
            "model": settings.model or None,
            "model_configured": bool(settings.model and settings.api_key),
            "max_model_calls": settings.max_calls,
            "policy_version": POLICY_VERSION,
            "demo_identity": "C001",
            "authentication": "session-cookie" if settings.auth_required else "demo-only",
            "staff_review_required": settings.staff_review_required,
            "asynchronous_jobs": True,
            "commerce_backend": "medusa-sandbox"
            if app.state.service.commerce.enabled
            else "local-simulation",
            "commerce_supported_actions": ["return"]
            if app.state.service.commerce.enabled
            else ["return", "cancel", "exchange"],
            "payment": "simulated",
            "engine": "LangGraph + SQLite checkpoints",
            "provider_host": urlparse(settings.base_url).hostname,
            "thinking": settings.thinking,
            "max_output_tokens": settings.max_output_tokens,
            "prompt_version": PROMPT_VERSION,
            "default_strategy": "multi",
            "strategies": ["single", "self_check", "multi", "adaptive"],
            "routing_version": "aftercare-risk-v1",
            "team_max_model_calls": settings.team_max_calls,
            "team_version": TEAM_VERSION,
        }

    @app.get("/api/orders")
    def orders(deleted: bool = False, customer_id=Depends(customer), svc=Depends(service)):
        return customer_records(svc, customer_id, "orders", deleted)

    @app.get("/api/policies")
    def policies(q: str = "", category: Literal["all", "store_rule", "law_reference"] = "all"):
        return {"version": POLICY_VERSION, "items": filter_policies(q, category)}

    @app.get("/api/runs")
    def runs(deleted: bool = False, customer_id=Depends(customer), svc=Depends(service)):
        return customer_records(svc, customer_id, "runs", deleted)

    @app.post("/api/runs", status_code=201)
    def start(request: CreateRun, customer_id=Depends(customer), svc=Depends(service)):
        return guarded(lambda: svc.start(customer_id, request))

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, customer_id=Depends(customer), svc=Depends(service)):
        return guarded(lambda: svc.view(run_id, customer_id))

    @app.post("/api/runs/{run_id}/messages")
    def message(
        run_id: str, body: CaseMessage, request: Request, customer_id=Depends(customer), svc=Depends(service)
    ):
        user = getattr(request.state, "user", None)
        name = user["username"] if user else customer_id
        return guarded(lambda: svc.message(run_id, "customer", name, body.body, customer_id))

    @app.post("/api/runs/{run_id}/resume")
    def resume(run_id: str, request: ResumeRun, customer_id=Depends(customer), svc=Depends(service)):
        return guarded(lambda: svc.resume(customer_id, run_id, request))

    @app.post("/api/runs/{run_id}/retry")
    def retry(run_id: str, customer_id=Depends(customer), svc=Depends(service)):
        def recover():
            with svc.lock:
                view = svc.view(run_id, customer_id)
                if view["read_only"] or view["mode"] != svc.settings.mode:
                    raise ValueError("此任务不支持在当前模式下恢复，请新建申请。")
                if view["budget_exhausted"]:
                    raise ValueError("当前版本模型调用已达上限，请转人工处理或新建申请。")
                if view["status"] == "retryable" and not view["recoverable"] and not view["receipt"]:
                    payload = app.state.jobs.recover_input(run_id)
                    if payload and payload.get("revision", 1) == view["revision"]:
                        return svc._drive(run_id, payload)
                return svc.retry(customer_id, run_id)

        return guarded(recover)

    @app.post("/api/runs/{run_id}/handoff")
    def handoff(run_id: str, customer_id=Depends(customer), svc=Depends(service)):
        def submit():
            with svc.lock:
                view = svc.view(run_id, customer_id)
                if view["read_only"]:
                    raise ValueError("此任务仅供查看")
                # Requesting support from an old link also restores customer list visibility.
                with svc.store.connect() as db:
                    db.execute(
                        "DELETE FROM customer_visibility WHERE customer_id=? AND ((kind='runs' AND record_id=?) OR (kind='orders' AND record_id=?))",
                        (customer_id, run_id, (view.get("plan") or {}).get("order_id")),
                    )
                svc.ops.submit(run_id)
                svc.ops.audit(customer_id, "request_support", run_id)
                return svc.view(run_id, customer_id)

        return guarded(submit)

    @app.get("/api/receipts")
    def receipts(customer_id=Depends(customer), svc=Depends(service)):
        return svc.store.receipts(customer_id)

    @app.get("/api/evaluations")
    def evaluation_status():
        path = settings.data_dir / "evaluation.json"
        return {
            "running": app.state.eval_running,
            "report": json.loads(path.read_text(encoding="utf-8")) if path.exists() else None,
        }

    @app.post("/api/evaluations/run", status_code=202)
    def run_evaluation():
        if not app.state.eval_lock.acquire(blocking=False):
            raise HTTPException(409, "评测正在运行")
        app.state.eval_running = True

        def work():
            from .evaluation import evaluate

            try:
                evaluate(settings.data_dir / "evaluation.json")
            finally:
                app.state.eval_running = False
                app.state.eval_lock.release()

        threading.Thread(target=work, daemon=True).start()
        return {
            "running": True,
            "mode": "demo",
            "note": "仅运行隔离的规则与恢复回归，不调用付费模型，不修改演示订单。",
        }

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/model-evaluations")
    def model_evaluations():
        return app.state.model_evaluations.view()

    @app.post("/api/model-evaluations", status_code=202)
    def start_model_evaluation(request: ModelEvaluationRequest):
        return guarded(
            lambda: app.state.model_evaluations.start(request.case_ids, request.max_calls, request.strategy)
        )

    @app.post("/api/model-evaluations/{job_id}/cancel")
    def cancel_model_evaluation(job_id: str):
        return guarded(lambda: app.state.model_evaluations.cancel(job_id))

    @app.get("/api/model-evaluations/{job_id}/report")
    def model_evaluation_report(job_id: str):
        report = guarded(lambda: app.state.model_evaluations.read(job_id))
        return JSONResponse(report, headers={"Content-Disposition": f'attachment; filename="{job_id}.json"'})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
