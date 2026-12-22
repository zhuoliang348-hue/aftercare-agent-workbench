import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .risk import execution_status, score_risk


def now():
    return datetime.now(timezone.utc).isoformat()


def uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


PRODUCT_DETAILS = {
    "机械键盘": ("digital", "87键红轴 · 曜石黑"),
    "USB-C 数据线": ("accessory", "1.5m 快充 · 编织款"),
    "无线鼠标": ("accessory", "双模静音 · 曜石黑"),
    "降噪耳机": ("digital", "主动降噪 · 星河灰"),
    "刻字马克杯": ("custom", "350ml 陶瓷 · 激光定制"),
    "阅读台灯": ("home", "护眼调光 · 暖白光"),
    "已拆封卫生用品": ("hygiene", "日常个护 · 已拆封"),
}
PRODUCT_CATEGORIES = {
    "custom": ("定制", "刻字"),
    "hygiene": ("卫生", "个护"),
    "digital": ("键盘", "耳机", "手机", "相机", "平板"),
    "accessory": ("数据线", "鼠标", "充电", "保护壳"),
    "home": ("台灯", "杯", "抱枕", "收纳"),
}


def item_display(item, status, signed_days):
    name = item["name"]
    category = next(
        (category for category, terms in PRODUCT_CATEGORIES.items() if any(term in name for term in terms)),
        "general",
    )
    category, spec = PRODUCT_DETAILS.get(name, (category, "标准款"))
    if item["personalized"]:
        category = "custom"
    elif item["hygiene_opened"]:
        category = "hygiene"

    if status == "cancelled":
        badges = ["已取消"]
    elif item["serviced"] >= item["quantity"]:
        badges = ["已全部售后"]
    elif status == "pending":
        badges = ["待发货可取消"]
    elif status == "shipped":
        badges = ["运输中"]
    elif status == "historical" or signed_days is None or signed_days < 0:
        badges = ["售后状态待核验"]
    else:
        badges = []
        if item["personalized"]:
            badges.append("定制品·质量可售后")
        if item["hygiene_opened"]:
            badges.append("拆封需核验")
        if not badges:
            badges.append("已超7天·支持质量售后" if signed_days > 7 else "7天无理由")
    return {"category": category, "sku_spec": spec, "service_badges": badges}


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "business.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, status TEXT NOT NULL,
                    delivered_at TEXT, version INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), name TEXT NOT NULL,
                    price_cents INTEGER NOT NULL, quantity INTEGER NOT NULL, serviced INTEGER NOT NULL DEFAULT 0,
                    personalized INTEGER NOT NULL DEFAULT 0, hygiene_opened INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, message TEXT NOT NULL,
                    status TEXT NOT NULL, strategy TEXT NOT NULL, mode TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, actor TEXT NOT NULL,
                    kind TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, run_id TEXT UNIQUE NOT NULL, customer_id TEXT NOT NULL,
                    order_id TEXT NOT NULL, item_id TEXT, action TEXT NOT NULL, quantity INTEGER NOT NULL,
                    amount_cents INTEGER NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS injected_faults (run_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS order_sources (
                    order_id TEXT PRIMARY KEY REFERENCES orders(id), dataset_id TEXT NOT NULL,
                    source_json TEXT NOT NULL);
            """)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS order_settlements(order_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operation_settlements(run_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS case_heads(run_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, message TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS plan_versions(run_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    snapshot TEXT NOT NULL, actor TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(run_id,revision));
                CREATE TABLE IF NOT EXISTS customer_visibility(customer_id TEXT NOT NULL, kind TEXT NOT NULL,
                    record_id TEXT NOT NULL, deleted_at TEXT NOT NULL, PRIMARY KEY(customer_id,kind,record_id));
                CREATE TABLE IF NOT EXISTS case_messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    sender_role TEXT NOT NULL, sender_name TEXT NOT NULL, body TEXT NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_case_messages_run ON case_messages(run_id, id);
                CREATE INDEX IF NOT EXISTS idx_case_staff_reply ON case_messages(run_id, id)
                    WHERE sender_role IN ('support','admin');
                CREATE TABLE IF NOT EXISTS attachments(id TEXT PRIMARY KEY,run_id TEXT,customer_id TEXT,
                    filename TEXT,media_type TEXT,sha256 TEXT,created_at TEXT);
                CREATE INDEX IF NOT EXISTS idx_attachments_run ON attachments(run_id);
                CREATE TABLE IF NOT EXISTS order_timestamps(order_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                    basis TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS capture_order_creation AFTER INSERT ON orders BEGIN
                    INSERT OR IGNORE INTO order_timestamps VALUES(NEW.id,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'创建时间');
                END;
            """)
            # Backfill only timestamps supported by existing business evidence.
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "audit" in tables:
                for record in db.execute(
                    "SELECT target,created_at FROM audit WHERE action IN ('sandbox_orders','settlement_demo') ORDER BY id"
                ):
                    for order_id in record[0].split(","):
                        db.execute(
                            "INSERT OR IGNORE INTO order_timestamps VALUES(?,?,'创建时间')",
                            (order_id, record[1]),
                        )
            if "dataset_imports" in tables:
                for record in db.execute("SELECT order_id,source_json FROM order_sources"):
                    source = json.loads(record[1])
                    stamp = db.execute(
                        "SELECT created_at FROM dataset_imports WHERE id=?", (source.get("batch_id"),)
                    ).fetchone()
                    if stamp:
                        db.execute(
                            "INSERT OR IGNORE INTO order_timestamps VALUES(?,?,'导入时间')",
                            (record[0], stamp[0]),
                        )
            if "revision" not in {r[1] for r in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
            db.execute("CREATE INDEX IF NOT EXISTS idx_events_run_revision_kind ON events(run_id,revision,kind,id)")
            if not db.execute("SELECT 1 FROM orders LIMIT 1").fetchone():
                seed = [
                    (
                        "O1001",
                        "C001",
                        "delivered",
                        3,
                        [("I1001", "机械键盘", 39900, 1, 0, 0), ("I1002", "USB-C 数据线", 4900, 2, 0, 0)],
                    ),
                    ("O1002", "C001", "pending", None, [("I2001", "无线鼠标", 15900, 1, 0, 0)]),
                    ("O1003", "C001", "delivered", 12, [("I3001", "降噪耳机", 69900, 1, 0, 0)]),
                    ("O1004", "C001", "delivered", 3, [("I4001", "刻字马克杯", 12900, 1, 1, 0)]),
                    ("O1005", "C001", "shipped", None, [("I5001", "阅读台灯", 19900, 1, 0, 0)]),
                    ("O1006", "C001", "delivered", 2, [("I6001", "已拆封卫生用品", 3900, 1, 0, 1)]),
                    ("O9001", "C002", "delivered", 1, [("I9001", "其他客户的商品", 99900, 1, 0, 0)]),
                ]
                created_days = {
                    "O1001": 5, "O1002": 1, "O1003": 15, "O1004": 6, "O1005": 2, "O1006": 4, "O9001": 3,
                }
                stamp = datetime.now(timezone.utc)
                for order_id, customer, status, days, items in seed:
                    delivered = (stamp - timedelta(days=days)).isoformat() if days is not None else None
                    db.execute(
                        "INSERT INTO orders(id,customer_id,status,delivered_at) VALUES(?,?,?,?)",
                        (order_id, customer, status, delivered),
                    )
                    db.execute(
                        "UPDATE order_timestamps SET created_at=? WHERE order_id=?",
                        ((stamp - timedelta(days=created_days[order_id])).isoformat(), order_id),
                    )
                    for item_id, name, price, quantity, custom, opened in items:
                        db.execute(
                            "INSERT INTO items(id,order_id,name,price_cents,quantity,personalized,hygiene_opened) VALUES(?,?,?,?,?,?,?)",
                            (item_id, order_id, name, price, quantity, custom, opened),
                        )

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        try:
            with db:
                yield db
        finally:
            db.close()

    def order(self, customer, order_id, db=None):
        if db is None:
            with self.connect() as conn:
                return self.order(customer, order_id, conn)
        row = db.execute("SELECT * FROM orders WHERE id=? AND customer_id=?", (order_id, customer)).fetchone()
        if not row:
            return None
        order = dict(row)
        order["customer_deleted"] = self.is_deleted(customer, "orders", order_id, db)
        timestamp = db.execute(
            "SELECT created_at,basis FROM order_timestamps WHERE order_id=?", (order_id,)
        ).fetchone()
        order["display_time"] = timestamp[0] if timestamp else order["delivered_at"]
        order["time_basis"] = timestamp[1] if timestamp else "签收时间（创建时间缺失）"
        source = db.execute("SELECT source_json FROM order_sources WHERE order_id=?", (order_id,)).fetchone()
        if source:
            order["source"] = json.loads(source["source_json"])
            order["currency"] = order["source"]["currency"]
            if order["source"].get("mode") == "history":
                order["display_time"] = order["source"].get("invoice_date")
                order["time_basis"] = "原交易时间（原始数据时区未注明）"
        else:
            order["currency"] = "CNY"
        order["items"] = [
            dict(x) for x in db.execute("SELECT * FROM items WHERE order_id=? ORDER BY id", (order_id,))
        ]
        settlement = db.execute(
            "SELECT snapshot FROM order_settlements WHERE order_id=?", (order_id,)
        ).fetchone()
        if settlement:
            order["settlement"] = json.loads(settlement[0])
            rows = list(
                db.execute(
                    "SELECT o.amount_cents,s.snapshot FROM operations o LEFT JOIN operation_settlements s ON s.run_id=o.run_id WHERE o.order_id=?",
                    (order_id,),
                )
            )
            order["refund_totals"] = {
                "approved_cash_reserved_cents": sum(r[0] for r in rows),
                "shipping_reserved_cents": sum(
                    json.loads(r[1]).get("shipping_refund_cents", 0) for r in rows if r[1]
                ),
                "points_pending": sum(json.loads(r[1]).get("points_to_return", 0) for r in rows if r[1]),
            }
        signed = datetime.fromisoformat(order["delivered_at"]) if order["delivered_at"] else None
        stamp = datetime.now(timezone.utc)
        aware = signed is not None and signed.tzinfo is not None
        order["delivered_days"] = (stamp - signed).days if aware else None
        china = timezone(timedelta(hours=8))
        signed_days = (stamp.astimezone(china).date() - signed.astimezone(china).date()).days if aware else None
        for item in order["items"]:
            item.update(item_display(item, order["status"], signed_days))
        order["total_cents"] = (
            order["settlement"]["cash_paid_cents"]
            if order.get("settlement")
            else sum(item["price_cents"] * item["quantity"] for item in order["items"])
        )
        order["remaining_quantity"] = sum(max(0, item["quantity"] - item["serviced"]) for item in order["items"])
        return order

    def is_deleted(self, customer, kind, record_id, db=None):
        if db is None:
            with self.connect() as conn:
                return self.is_deleted(customer, kind, record_id, conn)
        return bool(
            db.execute(
                "SELECT 1 FROM customer_visibility WHERE customer_id=? AND kind=? AND record_id=?",
                (customer, kind, record_id),
            ).fetchone()
        )

    def orders(self, customer, deleted=False):
        with self.connect() as db:
            ids = [
                r[0]
                for r in db.execute(
                    "SELECT id FROM orders WHERE customer_id=? ORDER BY rowid DESC", (customer,)
                )
            ]
            orders = [
                self.order(customer, order_id, db)
                for order_id in ids
                if self.is_deleted(customer, "orders", order_id, db) == deleted
            ]

            def timestamp(order):
                try:
                    stamp = datetime.fromisoformat(order["display_time"].replace("Z", "+00:00"))
                    return stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).timestamp()
                except (ValueError, TypeError, AttributeError):
                    return float("-inf")

            return sorted(orders, key=timestamp, reverse=True)

    def create_run(self, customer, request, mode):
        run_id = uid("run")
        with self.connect() as db:
            db.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,NULL)",
                (run_id, customer, request.message, "running", request.strategy, mode, now(), now()),
            )
        return run_id

    def run(self, run_id, customer=None):
        with self.connect() as db:
            query = "SELECT * FROM runs WHERE id=?" + (" AND customer_id=?" if customer else "")
            row = db.execute(query, (run_id, customer) if customer else (run_id,)).fetchone()
            return dict(row) if row else None

    def runs(self, customer, deleted=False):
        with self.connect() as db:
            rows = db.execute(
                "SELECT r.*,h.message AS current_message,h.revision FROM runs r "
                "LEFT JOIN case_heads h ON h.run_id=r.id WHERE r.customer_id=? AND "
                "EXISTS(SELECT 1 FROM customer_visibility v WHERE v.customer_id=r.customer_id "
                "AND v.kind='runs' AND v.record_id=r.id)=? ORDER BY julianday(r.updated_at) DESC,r.rowid DESC",
                (customer, int(deleted)),
            ).fetchall()
            return self.summarize_runs(db, rows)

    @staticmethod
    def summarize_runs(db, rows):
        """Read the latest audited plan and validation in the current revision, plus indexed list metadata."""
        if not rows:
            return []
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('reviews','commerce_operations')"
        )}
        review_table = (
            "reviews" if "reviews" in tables
            else "(SELECT NULL run_id,NULL status,NULL customer_confirmed,NULL confirmed_revision WHERE 0)"
        )
        commerce_status = (
            "(SELECT status FROM commerce_operations WHERE run_id=f.id LIMIT 1)"
            if "commerce_operations" in tables else "NULL"
        )
        facts = {
            row["id"]: row for row in db.execute(f"""
                WITH current AS (
                    SELECT r.id, r.customer_id, COALESCE(h.revision,1) AS revision,
                        (SELECT id FROM events WHERE run_id=r.id AND revision=COALESCE(h.revision,1)
                            AND kind='plan' ORDER BY id DESC LIMIT 1) AS plan_event
                    FROM json_each(?) ids JOIN runs r ON r.id=ids.value
                    LEFT JOIN case_heads h ON h.run_id=r.id
                ), facts AS (
                    SELECT c.*, CASE WHEN json_valid(p.detail) THEN p.detail END AS plan,
                        (SELECT detail FROM events WHERE run_id=c.id AND revision=c.revision AND kind='validation'
                            AND id>COALESCE(c.plan_event,0) ORDER BY id DESC LIMIT 1) AS assessment,
                        (SELECT detail FROM events WHERE run_id=c.id AND revision=c.revision AND kind='risk_route'
                            AND id>COALESCE(c.plan_event,0) ORDER BY id DESC LIMIT 1) AS route_decision
                    FROM current c LEFT JOIN events p ON p.id=c.plan_event
                )
                SELECT f.*, o.id AS order_id, i.name AS item_name, op.id AS receipt_id,
                    op.amount_cents AS receipt_amount, op.action AS receipt_action, src.source_json,
                    s.order_id IS NOT NULL AS has_settlement,
                    EXISTS(SELECT 1 FROM items flags WHERE flags.order_id=o.id
                        AND (flags.id=i.id OR (i.id IS NULL AND json_extract(f.plan,'$.action')='cancel'))
                        AND (flags.personalized OR flags.hygiene_opened)) AS policy_exception,
                    rv.status AS review_status, rv.customer_confirmed, rv.confirmed_revision,
                    {commerce_status} AS external_status,
                    (SELECT count(*) FROM case_messages WHERE run_id=f.id) AS message_count,
                    (SELECT count(*) FROM attachments WHERE run_id=f.id) AS attachment_count,
                    m.id AS reply_id, m.sender_role, m.sender_name, m.body, m.created_at AS reply_at
                FROM facts f
                LEFT JOIN operations op ON op.run_id=f.id AND op.customer_id=f.customer_id
                LEFT JOIN orders o ON o.id=COALESCE(op.order_id,json_extract(f.plan,'$.order_id'))
                    AND o.customer_id=f.customer_id
                LEFT JOIN items i ON i.order_id=o.id AND i.id=COALESCE(op.item_id,json_extract(f.plan,'$.item_id'))
                LEFT JOIN order_sources src ON src.order_id=o.id
                LEFT JOIN order_settlements s ON s.order_id=o.id
                LEFT JOIN {review_table} rv ON rv.run_id=f.id
                LEFT JOIN case_messages m ON m.id=(
                    SELECT id FROM case_messages WHERE run_id=f.id AND sender_role IN ('support','admin')
                    ORDER BY id DESC LIMIT 1)
            """, (json.dumps([row["id"] for row in rows]),))
        }

        def event_data(value):
            try:
                data = json.loads(value) if value else None
            except (TypeError, ValueError):
                # Older traces may contain truncated details.
                return {}
            return data if isinstance(data, dict) else {}

        summaries = []
        for row in rows:
            fact = facts[row["id"]]
            plan = event_data(fact["plan"])
            assessment = event_data(fact["assessment"])
            route_decision = event_data(fact["route_decision"])
            program = assessment.get("program_assessment") or assessment
            action = plan.get("action") or fact["receipt_action"]
            estimate = program.get("amount_cents")
            if estimate is None:
                estimate = fact["receipt_amount"]
            reply = (
                {"id": fact["reply_id"], "run_id": row["id"], "sender_role": fact["sender_role"],
                 "sender_name": fact["sender_name"], "body": fact["body"], "created_at": fact["reply_at"]}
                if fact["reply_id"] is not None else None
            )
            risk = score_risk(
                status=row["status"], plan=plan, assessment=assessment, route_decision=route_decision,
                policy_exception=bool(fact["policy_exception"]), has_settlement=bool(fact["has_settlement"]),
                review_status=fact["review_status"], revision=fact["revision"],
                execution=execution_status(row["status"], fact["review_status"], fact["receipt_id"], fact["external_status"]),
            )
            summaries.append({
                **dict(row),
                "message": row["current_message"] or row["message"],
                "revision": fact["revision"],
                "order_id": fact["order_id"],
                "item_name": program.get("item_name") or fact["item_name"]
                or ("整单商品" if action == "cancel" and fact["order_id"] else None),
                "action": action,
                "estimated_amount_cents": estimate,
                "currency": event_data(fact["source_json"]).get("currency") or program.get("currency") or "CNY",
                "receipt_id": fact["receipt_id"],
                "review_status": fact["review_status"],
                "customer_confirmed": bool(
                    fact["customer_confirmed"] and fact["confirmed_revision"] == fact["revision"]
                ),
                "effective_strategy": route_decision.get("path", row["strategy"]),
                "message_count": fact["message_count"],
                "attachment_count": fact["attachment_count"],
                "latest_staff_reply": reply,
                **risk,
            })
        return summaries

    def update_run(self, run_id, status, error=None, db=None):
        if db is None:
            with self.connect() as conn:
                return self.update_run(run_id, status, error, db=conn)
        db.execute("UPDATE runs SET status=?,error=?,updated_at=? WHERE id=?", (status, error, now(), run_id))

    def add_case_message(self, run_id, sender_role, sender_name, body, db=None):
        if db is None:
            with self.connect() as conn:
                return self.add_case_message(run_id, sender_role, sender_name, body, db=conn)
        return db.execute(
            "INSERT INTO case_messages(run_id,sender_role,sender_name,body,created_at) VALUES(?,?,?,?,?)",
            (run_id, sender_role, sender_name, body, now()),
        ).lastrowid

    def case_messages(self, run_id):
        with self.connect() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM case_messages WHERE run_id=? ORDER BY id", (run_id,)
                )
            ]

    def event(self, run_id, actor, kind, title, detail="", db=None):
        if db is None:
            with self.connect() as conn:
                return self.event(run_id, actor, kind, title, detail, db=conn)
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        db.execute(
            "INSERT INTO events(run_id,actor,kind,title,detail,created_at,revision) VALUES(?,?,?,?,?,?,?)",
            (run_id, actor, kind, title, detail[:12000], now(), self.revision(run_id, db)),
        )

    def events(self, run_id, revision=None):
        with self.connect() as db:
            query = (
                "SELECT * FROM events WHERE run_id=?"
                + (" AND revision=?" if revision is not None else "")
                + " ORDER BY id"
            )
            return [
                dict(r) for r in db.execute(query, (run_id, revision) if revision is not None else (run_id,))
            ]

    def revision(self, run_id, db=None):
        if db is None:
            with self.connect() as conn:
                return self.revision(run_id, conn)
        row = db.execute("SELECT revision FROM case_heads WHERE run_id=?", (run_id,)).fetchone()
        return row[0] if row else 1

    def versions(self, run_id):
        with self.connect() as db:
            return [
                {**dict(r), "snapshot": json.loads(r["snapshot"])}
                for r in db.execute("SELECT * FROM plan_versions WHERE run_id=? ORDER BY revision", (run_id,))
            ]

    def receipt(self, run_id, db=None):
        if db is None:
            with self.connect() as conn:
                return self.receipt(run_id, conn)
        row = db.execute("SELECT * FROM operations WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return None
        receipt = dict(row)
        order = self.order(receipt["customer_id"], receipt["order_id"], db)
        receipt["currency"] = order["currency"] if order else "CNY"
        settlement = db.execute(
            "SELECT snapshot FROM operation_settlements WHERE run_id=?", (run_id,)
        ).fetchone()
        if settlement:
            receipt["settlement"] = json.loads(settlement[0])
        return receipt

    def receipts(self, customer):
        with self.connect() as db:
            return [
                self.receipt(r["run_id"], db)
                for r in db.execute(
                    "SELECT o.* FROM operations o WHERE customer_id=? AND NOT EXISTS(SELECT 1 FROM customer_visibility v WHERE v.customer_id=o.customer_id AND v.kind='runs' AND v.record_id=o.run_id) ORDER BY julianday(created_at) DESC,o.rowid DESC",
                    (customer,),
                )
            ]

    def claim_fault(self, run_id):
        with self.connect() as db:
            result = db.execute("INSERT OR IGNORE INTO injected_faults VALUES(?)", (run_id,))
            return result.rowcount == 1
