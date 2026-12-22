"""Authenticated customer and support endpoints."""

import time
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .models import CaseMessage, ResumeRun

QUICK_REPLIES = (
    {"title": "补充破损凭证", "category": "凭证补充",
     "body": "您好，为了核对商品情况，请提供能显示问题部位的照片，以及外包装、物流面单或已有的开箱记录。请遮盖地址、电话等无关个人信息。"},
    {"title": "退货寄回与验收", "category": "退货流程",
     "body": "请以工单内确认的退货地址和寄回说明为准，寄出后保留物流凭证。收到退回商品后，我们会核对商品、配件与数量，并在工单里更新进度。"},
    {"title": "定制商品质量核验", "category": "规则解释",
     "body": "定作商品通常不适用七日无理由退货。如商品存在质量问题，仍可核实相应售后责任。请说明问题并提供现有凭证，便于核对处理方式。"},
    {"title": "优惠分摊退款口径", "category": "退款核算",
     "body": "我们会根据交易时的实付金额与适用的优惠规则核算。若是部分退货，还需核对满减、优惠券或赠品是否受影响，核对后的明细会在方案中展示。"},
    {"title": "复杂工单核实进度", "category": "人工跟进",
     "body": "已收到你的补充说明。我们正在核对订单、凭证及适用规则，核对有进展后会在本工单更新。如有新信息，也可直接在这里留言。"},
    {"title": "确认修订后的方案", "category": "方案确认",
     "body": "售后方案已更新，请打开原工单核对商品、数量与金额，并在确认无误后提交当前版本的确认。此前的确认已失效。"},
)


class Login(BaseModel):
    username: str = Field(max_length=60)
    password: str = Field(max_length=200)


class Decision(BaseModel):
    revision: int | None = Field(default=None, ge=1)
    approval_token: str | None = None
    note: str = Field(default="", max_length=1000)
    message: str = Field(default="", max_length=2000)


def install_console(app, settings):
    attempts = {}
    workspaces = {"customer", "support", "admin"}

    def session_for(request):
        workspace = request.headers.get("x-workspace") or request.query_params.get("workspace")
        if (
            not workspace
            and request.url.path.startswith("/api/jobs/")
            and request.url.path.endswith("/events")
        ):
            workspace = "customer"
        if workspace:
            if workspace not in workspaces:
                return None, None
            token = request.cookies.get("aftercare_session_" + workspace)
            # Permit sessions issued before workspace cookies were introduced.
            token = token or request.cookies.get("aftercare_session")
            user = app.state.service.ops.user(token)
            if not user or user["role"] != workspace:
                return None, None
            return user, token
        token = request.cookies.get("aftercare_session")
        return app.state.service.ops.user(token), token

    @app.middleware("http")
    async def authentication(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and urlparse(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "请求来源无效"}, status_code=403)
        if not settings.auth_required or not request.url.path.startswith("/api/"):
            return await call_next(request)
        if request.url.path in ("/api/health", "/api/auth/login", "/api/auth/session"):
            return await call_next(request)
        user, token = session_for(request)
        if not user:
            return JSONResponse({"detail": "请先登录"}, status_code=401)
        request.state.user = user
        request.state.session_token = token
        path = request.url.path
        if path.startswith(("/api/desk", "/api/metrics")) and user["role"] not in ("support", "admin"):
            return JSONResponse({"detail": "需要客服权限"}, status_code=403)
        if (
            path.startswith(("/api/evaluations", "/api/model-evaluations", "/api/admin"))
            and user["role"] != "admin"
        ):
            return JSONResponse({"detail": "需要管理员权限"}, status_code=403)
        if user["role"] != "customer" and path.startswith(
            ("/api/runs", "/api/orders", "/api/receipts", "/api/jobs")
        ):
            return JSONResponse({"detail": "请使用客服工作台"}, status_code=403)
        return await call_next(request)

    @app.get("/operations")
    def operations_page():
        from .main import STATIC

        return FileResponse(STATIC / "operations.html")

    @app.post("/api/auth/login")
    def login(body: Login, request: Request):
        key = request.client.host
        stamp, count = attempts.get(key, (time.time(), 0))
        if time.time() - stamp > 60:
            stamp, count = time.time(), 0
        attempts[key] = (stamp, count + 1)
        if count >= 10:
            raise HTTPException(429, "登录尝试过多，请稍后再试")
        try:
            token = app.state.service.ops.login(body.username, body.password)
        except ValueError:
            raise HTTPException(401, "账号或密码错误") from None
        user = app.state.service.ops.user(token)
        result = JSONResponse({**user, "workspace": user["role"]})
        for name in ("aftercare_session", "aftercare_session_" + user["role"]):
            result.set_cookie(
                name,
                token,
                httponly=True,
                samesite="lax",
                secure=request.url.scheme == "https",
                max_age=28800,
            )
        return result

    @app.get("/api/auth/session")
    def session(request: Request):
        user, _ = session_for(request)
        data = (
            {"authenticated": True, "user": user, "workspace": user["role"]}
            if user
            else {"authenticated": False, "user": None, "auth_required": settings.auth_required}
        )
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/auth/me")
    def me(request: Request):
        user = getattr(request.state, "user", None)
        return {**user, "workspace": user["role"]} if user else {"role": "demo", "username": "demo"}

    @app.post("/api/auth/logout")
    def logout(request: Request):
        token = getattr(request.state, "session_token", None) or request.cookies.get("aftercare_session", "")
        user = getattr(request.state, "user", None)
        app.state.service.ops.logout(token)
        result = JSONResponse({"ok": True})
        if user:
            result.delete_cookie("aftercare_session_" + user["role"])
        if request.cookies.get("aftercare_session") == token:
            result.delete_cookie("aftercare_session")
        return result

    def staff(request):
        user = getattr(request.state, "user", None)
        if not user or user["role"] not in ("support", "admin"):
            raise HTTPException(403, "需要登录客服账户")
        return user["username"]

    @app.get("/api/desk")
    def tickets(request: Request, status: str | None = None, risk: Literal["high", "medium", "low"] | None = None):
        staff(request)
        svc = app.state.service
        with svc.lock:
            return svc.ops.tickets(status, risk)

    @app.get("/api/desk/quick-replies")
    def quick_replies(request: Request):
        staff(request)
        return QUICK_REPLIES

    @app.get("/api/desk/{run_id}")
    def ticket(run_id: str, request: Request):
        staff(request)
        try:
            return app.state.service.view(run_id)
        except KeyError:
            raise HTTPException(404, "工单不存在") from None

    @app.post("/api/desk/{run_id}/reply")
    def reply(run_id: str, body: CaseMessage, request: Request):
        actor = staff(request)
        try:
            return app.state.service.message(run_id, request.state.user["role"], actor, body.body)
        except KeyError:
            raise HTTPException(404, "工单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/desk/{run_id}/{action}")
    def decide(run_id: str, action: str, body: Decision, request: Request):
        actor = staff(request)
        svc = app.state.service
        with svc.lock:
            try:
                current = svc.view(run_id)
                if body.revision != current["revision"]:
                    raise ValueError("方案版本已更新或缺少版本信息，请刷新工单后再操作")
                if action == "claim":
                    svc.ops.decide(run_id, actor, "claimed", body.note)
                elif action == "reject" and current["status"] in ("retryable", "handoff"):
                    return svc.reject_unexecuted(run_id, actor, body.note, body.revision)
                elif action in ("approve", "reject"):
                    if current["status"] != "awaiting_approval":
                        raise ValueError("请先补充明确方案后再审批")
                    if not (current.get("review") or {}).get("customer_confirmed"):
                        raise ValueError("客户尚未确认当前方案，请等待客户明确确认")
                    if (current.get("review") or {}).get("revision") != current["revision"]:
                        raise ValueError("复核记录不属于当前方案版本，请核查原工单")
                    if body.approval_token != current["approval_token"] or (
                        (current.get("review") or {}).get("confirmed_revision") != current["revision"]
                    ):
                        raise ValueError("客户确认或客服页面不是当前方案版本，请刷新后重新确认")
                    resume_request = ResumeRun(
                        revision=current["revision"],
                        approve=action == "approve",
                        approval_token=current["approval_token"],
                    )
                    svc.validate_resume(current["customer_id"], run_id, resume_request)
                    svc.ops.decide(
                        run_id, actor, "approved" if action == "approve" else "rejected", body.note
                    )
                    return svc.resume(
                        current["customer_id"],
                        run_id,
                        resume_request,
                        reviewed=True,
                    )
                elif action == "recover":
                    review = current.get("review") or {}
                    if review.get("assignee") != actor and request.state.user["role"] != "admin":
                        raise ValueError("仅原审批客服或管理员可以恢复此执行")
                    if (
                        review.get("status") not in ("approved", "rejected")
                        or review.get("revision") != current["revision"]
                    ):
                        raise ValueError("没有当前方案的已登记审批决定，不能恢复执行")
                    if review["status"] == "approved" and (
                        not review.get("customer_confirmed")
                        or review.get("confirmed_revision") != current["revision"]
                    ):
                        raise ValueError("当前版本缺少有效客户确认，不能恢复执行")
                    if current["budget_exhausted"]:
                        raise ValueError("当前版本模型调用已达上限，无法恢复此检查点")
                    svc.ops.audit(actor, "recover_execution", run_id, f"revision={current['revision']}")
                    if current["status"] == "retryable":
                        return svc.retry(current["customer_id"], run_id)
                    if current["status"] in ("completed", "rejected", "cancelled", "stale"):
                        return current
                    if current["status"] != "awaiting_approval":
                        raise ValueError("此任务尚不能恢复，请核查检查点")
                    return svc.resume(
                        current["customer_id"],
                        run_id,
                        ResumeRun(
                            revision=current["revision"],
                            approve=review["status"] == "approved",
                            approval_token=current["approval_token"],
                        ),
                        reviewed=True,
                    )
                elif action == "revise":
                    message = body.message.strip()
                    if not message:
                        raise ValueError("请输入修订后的客户诉求，复核备注不会作为申请")
                    return svc.revise(run_id, actor, message, body.note, body.revision)
                else:
                    raise ValueError("未知操作")
                return svc.view(run_id)
            except (KeyError, ValueError) as exc:
                raise HTTPException(409, str(exc)) from None

    @app.get("/api/metrics")
    def metrics(request: Request):
        staff(request)
        return app.state.service.ops.metrics()

    @app.post("/api/admin/sandbox-orders", status_code=201)
    def sandbox_orders(request: Request):
        user = getattr(request.state, "user", None)
        if not user or user["role"] != "admin":
            raise HTTPException(403, "需要管理员权限")
        svc = app.state.service
        stamp = datetime.now(timezone(timedelta(hours=8)))
        prefix = stamp.strftime("%Y%m%d")
        created = []
        with svc.lock, svc.store.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sandbox_batches(id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT)"
            )
            batch = db.execute(
                "INSERT INTO sandbox_batches(created_at) VALUES(?)", (stamp.isoformat(),)
            ).lastrowid
            batch_prefix = prefix + f"{batch:04d}"
            for suffix, status, products in [
                ("01", "delivered", [("机械键盘", 39900, 1, 0), ("USB-C 数据线", 4900, 2, 0)]),
                ("02", "pending", [("无线鼠标", 15900, 1, 0)]),
                ("03", "delivered", [("刻字马克杯", 12900, 1, 1)]),
            ]:
                order_id = "O" + batch_prefix + suffix
                inserted = db.execute(
                    "INSERT OR IGNORE INTO orders VALUES(?,?,?,?,0)",
                    (
                        order_id,
                        "C001",
                        status,
                        (stamp - timedelta(days=1)).isoformat() if status == "delivered" else None,
                    ),
                )
                if inserted.rowcount:
                    for i, (name, price, quantity, custom) in enumerate(products):
                        db.execute(
                            "INSERT INTO items VALUES(?,?,?,?,?,0,?,0)",
                            ("I" + batch_prefix + suffix + str(i), order_id, name, price, quantity, custom),
                        )
                created.append(order_id)
        svc.ops.audit(user["username"], "sandbox_orders", ",".join(created), "本地合成订单；不重置已有数据")
        return {
            "order_ids": created,
            "customer_id": "C001",
            "scope": "sandbox",
            "batch_id": batch,
            "note": "每次创建独立演示批次，不重置任何已有订单或已处理数量。",
        }
