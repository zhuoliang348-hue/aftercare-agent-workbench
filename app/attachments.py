"""Private evidence storage. Uploads are evidence, not automatic proof of quality."""

import hashlib
import secrets

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

from .store import now


def install_attachments(app):
    def identity(request):
        user = getattr(request.state, "user", None)
        if user:
            return user
        customer = request.headers.get("x-customer-id", "C001")
        if customer not in ("C001", "C002"):
            raise HTTPException(403, "无效的演示客户")
        return {"role": "customer", "customer_id": customer}

    def can_read(svc, run_id, user):
        if user["role"] == "customer":
            customer = user["customer_id"]
            return bool(customer and svc.store.run(run_id, customer))
        return user["role"] in ("support", "admin") and bool(svc.ops.review(run_id))

    @app.post("/api/attachments", status_code=201)
    async def upload(request: Request, run_id: str, filename: str = "evidence"):
        user = identity(request)
        store = app.state.service.store
        if user["role"] != "customer" or not can_read(app.state.service, run_id, user):
            raise HTTPException(404, "未找到当前客户的任务")
        content = bytearray()
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > 2 * 1024 * 1024:
                raise HTTPException(413, "附件不得超过2MB")
        if content.startswith(b"\x89PNG\r\n\x1a\n"):
            media = "image/png"
        elif content.startswith(b"\xff\xd8\xff"):
            media = "image/jpeg"
        elif content.startswith(b"%PDF-"):
            media = "application/pdf"
        else:
            raise HTTPException(415, "仅支持PNG、JPEG和PDF附件")
        key = secrets.token_hex(16)
        directory = store.path.parent / "attachments"
        directory.mkdir(exist_ok=True)
        name = filename.replace("\\", "/").split("/")[-1][:100] or "evidence"
        digest = hashlib.sha256(content).hexdigest()
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM attachments WHERE run_id=?", (run_id,)).fetchone()[0] >= 5:
                raise HTTPException(409, "每个任务最多5份附件")
            db.execute(
                "INSERT INTO attachments VALUES(?,?,?,?,?,?,?)",
                (key, run_id, user["customer_id"], name, media, digest, now()),
            )
            (directory / key).write_bytes(content)
        app.state.service.ops.audit(user["customer_id"], "attach_evidence", run_id, key)
        return {"id": key, "filename": name, "sha256": digest}

    @app.get("/api/attachments")
    def listing(request: Request, run_id: str):
        user = identity(request)
        svc = app.state.service
        store = svc.store
        if not can_read(svc, run_id, user):
            raise HTTPException(404, "任务不存在")
        with store.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM attachments WHERE run_id=?", (run_id,))]

    @app.get("/api/attachments/{attachment_id}")
    def download(attachment_id: str, request: Request, inline: bool = False):
        user = identity(request)
        svc = app.state.service
        store = svc.store
        with store.connect() as db:
            row = db.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,)).fetchone()
        if (
            not row
            or not can_read(svc, row["run_id"], user)
            or (user["role"] == "customer" and row["customer_id"] != user["customer_id"])
        ):
            raise HTTPException(404, "附件不存在")
        preview = inline and row["media_type"] in ("image/png", "image/jpeg")
        headers = {"X-Content-Type-Options": "nosniff"}
        if preview:
            headers.update({
                "Cache-Control": "private, no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            })
        return FileResponse(
            store.path.parent / "attachments" / row["id"],
            filename=row["filename"],
            media_type=row["media_type"] if preview else "application/octet-stream",
            content_disposition_type="inline" if preview else "attachment",
            headers=headers,
        )
