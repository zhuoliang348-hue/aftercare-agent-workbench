import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


def uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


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
            """)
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
                for order_id, customer, status, days, items in seed:
                    delivered = (
                        (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
                        if days is not None
                        else None
                    )
                    db.execute(
                        "INSERT INTO orders(id,customer_id,status,delivered_at) VALUES(?,?,?,?)",
                        (order_id, customer, status, delivered),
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
        order["items"] = [
            dict(x) for x in db.execute("SELECT * FROM items WHERE order_id=? ORDER BY id", (order_id,))
        ]
        if order["delivered_at"]:
            order["delivered_days"] = (
                datetime.now(timezone.utc) - datetime.fromisoformat(order["delivered_at"])
            ).days
        else:
            order["delivered_days"] = None
        return order

    def orders(self, customer):
        with self.connect() as db:
            ids = [
                r[0] for r in db.execute("SELECT id FROM orders WHERE customer_id=? ORDER BY id", (customer,))
            ]
            return [self.order(customer, order_id, db) for order_id in ids]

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

    def runs(self, customer):
        with self.connect() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM runs WHERE customer_id=? ORDER BY created_at DESC LIMIT 60", (customer,)
                )
            ]

    def update_run(self, run_id, status, error=None):
        with self.connect() as db:
            db.execute(
                "UPDATE runs SET status=?,error=?,updated_at=? WHERE id=?", (status, error, now(), run_id)
            )

    def event(self, run_id, actor, kind, title, detail=""):
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        with self.connect() as db:
            db.execute(
                "INSERT INTO events(run_id,actor,kind,title,detail,created_at) VALUES(?,?,?,?,?,?)",
                (run_id, actor, kind, title, detail[:12000], now()),
            )

    def events(self, run_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,))]

    def receipt(self, run_id, db=None):
        if db is None:
            with self.connect() as conn:
                return self.receipt(run_id, conn)
        row = db.execute("SELECT * FROM operations WHERE run_id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def receipts(self, customer):
        with self.connect() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM operations WHERE customer_id=? ORDER BY created_at DESC", (customer,)
                )
            ]

    def claim_fault(self, run_id):
        with self.connect() as db:
            result = db.execute("INSERT OR IGNORE INTO injected_faults VALUES(?)", (run_id,))
            return result.rowcount == 1
