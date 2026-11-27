import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .model_evaluation import ModelEvaluations
from .models import CreateRun, ModelEvaluationRequest, ResumeRun
from .policies import POLICIES, POLICY_VERSION
from .prompts import PROMPT_VERSION
from .team import TEAM_VERSION
from .workflow import Aftercare

STATIC = Path(__file__).parent / "static"


def create_app(settings=None):
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        app.state.service = Aftercare(settings)
        app.state.eval_lock = threading.Lock()
        app.state.eval_running = False
        app.state.model_evaluations = ModelEvaluations(settings)
        yield
        app.state.model_evaluations.close()
        app.state.service.close()

    app = FastAPI(title="Aftercare Lab · 售后协作台", version="0.2.0", lifespan=lifespan)

    def customer(x_customer_id: str = Header(default="C001")):
        # Explicit demo identity, not production authentication.
        if x_customer_id not in ("C001", "C002"):
            raise HTTPException(403, "无效的演示客户")
        return x_customer_id

    def service():
        return app.state.service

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
            "authentication": "demo-only",
            "payment": "simulated",
            "engine": "LangGraph + SQLite checkpoints",
            "provider_host": urlparse(settings.base_url).hostname,
            "thinking": settings.thinking,
            "max_output_tokens": settings.max_output_tokens,
            "prompt_version": PROMPT_VERSION,
            "default_strategy": "multi",
            "team_max_model_calls": settings.team_max_calls,
            "team_version": TEAM_VERSION,
        }

    @app.get("/api/orders")
    def orders(customer_id=Depends(customer), svc=Depends(service)):
        return svc.store.orders(customer_id)

    @app.get("/api/policies")
    def policies():
        return {"version": POLICY_VERSION, "items": POLICIES}

    @app.get("/api/runs")
    def runs(customer_id=Depends(customer), svc=Depends(service)):
        return svc.store.runs(customer_id)

    @app.post("/api/runs", status_code=201)
    def start(request: CreateRun, customer_id=Depends(customer), svc=Depends(service)):
        return svc.start(customer_id, request)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, customer_id=Depends(customer), svc=Depends(service)):
        return guarded(lambda: svc.view(run_id, customer_id))

    @app.post("/api/runs/{run_id}/resume")
    def resume(run_id: str, request: ResumeRun, customer_id=Depends(customer), svc=Depends(service)):
        return guarded(lambda: svc.resume(customer_id, run_id, request))

    @app.post("/api/runs/{run_id}/retry")
    def retry(run_id: str, customer_id=Depends(customer), svc=Depends(service)):
        return guarded(lambda: svc.retry(customer_id, run_id))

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
