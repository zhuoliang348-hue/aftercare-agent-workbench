"""Bounded local worker and resumable event stream, not a distributed queue."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from .models import CreateRun


class Jobs:
    def __init__(self, service):
        self.service = service
        self.submit_lock = threading.Lock()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aftercare")
        with service.store.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS background_jobs(run_id TEXT PRIMARY KEY, payload TEXT, status TEXT)"
            )
            rows = list(db.execute("SELECT run_id FROM background_jobs WHERE status IN ('queued','running')"))
            db.execute("UPDATE background_jobs SET status='interrupted' WHERE status IN ('queued','running')")
        for row in rows:
            service.store.update_run(row["run_id"], "retryable", "后台任务中断，请手动恢复原任务。")

    def submit(self, customer, request):
        with self.submit_lock, self.service.lock:
            return self._submit(customer, request)

    def _submit(self, customer, request):
        svc = self.service
        if request.order_id and svc.store.is_deleted(customer, "orders", request.order_id):
            raise ValueError("订单已从客户列表删除，请先在回收站恢复订单")
        with svc.store.connect() as db:
            if (
                db.execute(
                    "SELECT COUNT(*) FROM background_jobs WHERE status IN ('queued','running')"
                ).fetchone()[0]
                >= 8
            ):
                raise ValueError("任务队列繁忙，请稍后提交")
            run_id = svc.store.create_run(customer, request, svc.settings.mode)
            payload = {
                "revision": 1,
                "run_id": run_id,
                "customer_id": customer,
                "messages": [request.message],
                "selected_order": request.order_id,
                "strategy": request.strategy,
                "simulate_timeout": request.simulate_timeout,
                "clarifications": 0,
            }
            db.execute("INSERT INTO background_jobs VALUES(?,?,?)", (run_id, json.dumps(payload), "queued"))
            db.execute("INSERT INTO case_heads VALUES(?,1,?)", (run_id, request.message))
        svc.store.event(run_id, "用户", "request", "收到售后诉求", request.message)
        self.worker.submit(self.drive, run_id, payload)
        return {"id": run_id, "status": "running", "events_url": f"/api/jobs/{run_id}/events"}

    def drive(self, run_id, payload):
        svc = self.service
        try:
            with svc.lock:
                with svc.store.connect() as db:
                    db.execute("UPDATE background_jobs SET status='running' WHERE run_id=?", (run_id,))
                svc._drive(run_id, payload)
        finally:
            with svc.store.connect() as db:
                db.execute("UPDATE background_jobs SET status='finished' WHERE run_id=?", (run_id,))

    def recover_input(self, run_id):
        with self.service.store.connect() as db:
            row = db.execute("SELECT payload FROM background_jobs WHERE run_id=?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def close(self):
        self.worker.shutdown(wait=True)


def install_jobs(app, customer, service):
    customer_dependency = Depends(customer)

    @app.post("/api/jobs", status_code=202)
    def submit(body: CreateRun, customer_id=customer_dependency):
        try:
            return app.state.jobs.submit(customer_id, body)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/jobs/{run_id}/events")
    async def events(run_id: str, request: Request, customer_id=customer_dependency):
        svc = service()
        if not svc.store.run(run_id, customer_id):
            raise HTTPException(404, "任务不存在")
        try:
            cursor = max(0, int(request.headers.get("last-event-id", "0")))
        except ValueError:
            raise HTTPException(400, "事件游标无效") from None

        async def stream():
            nonlocal cursor
            while not await request.is_disconnected():
                for event in svc.store.events(run_id):
                    if event["id"] <= cursor:
                        continue
                    cursor = event["id"]
                    yield f"id: {cursor}\nevent: trace\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                row = svc.store.run(run_id, customer_id)
                if row["status"] != "running":
                    yield f"event: done\ndata: {json.dumps({'id': run_id, 'status': row['status']})}\n\n"
                    return
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )
