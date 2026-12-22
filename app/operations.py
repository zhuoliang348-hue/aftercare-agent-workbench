"""Local accounts, audit trail and human-review queue."""

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime

from .store import now


class Operations:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts(username TEXT PRIMARY KEY, salt TEXT, password TEXT,
                role TEXT, customer_id TEXT);
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, username TEXT, expires REAL);
            CREATE TABLE IF NOT EXISTS reviews(run_id TEXT PRIMARY KEY, status TEXT, assignee TEXT,
                note TEXT, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, actor TEXT, action TEXT,
                target TEXT, detail TEXT, created_at TEXT);
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_reviews_updated ON reviews(updated_at DESC)")
            columns = {row[1] for row in db.execute("PRAGMA table_info(reviews)")}
            if "customer_confirmed" not in columns:
                db.execute("ALTER TABLE reviews ADD COLUMN customer_confirmed INTEGER NOT NULL DEFAULT 0")
            if "revision" not in columns:
                db.execute("ALTER TABLE reviews ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
            if "confirmed_revision" not in columns:
                db.execute("ALTER TABLE reviews ADD COLUMN confirmed_revision INTEGER NOT NULL DEFAULT 0")
                db.execute("UPDATE reviews SET confirmed_revision=1 WHERE customer_confirmed=1")

    def bootstrap(self):
        """Generate local credentials once; never return credentials through an API."""
        credentials = []
        for username, role, customer in [
            ("customer", "customer", "C001"),
            ("customer2", "customer", "C002"),
            ("support", "support", None),
            ("admin", "admin", None),
        ]:
            with self.store.connect() as db:
                if db.execute("SELECT 1 FROM accounts WHERE username=?", (username,)).fetchone():
                    continue
                password = secrets.token_urlsafe(15)
                salt = secrets.token_hex(16)
                digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
                db.execute("INSERT INTO accounts VALUES(?,?,?,?,?)", (username, salt, digest, role, customer))
                credentials.append(f"{username}\t{password}\t{role}")
        if credentials:
            path = self.store.path.parent / "local-accounts.txt"
            with path.open("a", encoding="utf-8") as stream:
                stream.write("\n".join(credentials) + "\n")
            path.chmod(0o600)

    def login(self, username, password):
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM accounts WHERE username=?", (username,)).fetchone()
            salt = bytes.fromhex(row["salt"]) if row else bytes(16)
            digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()
            if not row or not hmac.compare_digest(digest, row["password"]):
                raise ValueError("账号或密码错误")
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), username, time.time() + 28800),
            )
        self.audit(username, "login", username)
        return token

    def user(self, token):
        if not token:
            return None
        with self.store.connect() as db:
            row = db.execute(
                "SELECT a.username,a.role,a.customer_id FROM accounts a JOIN sessions s "
                "ON a.username=s.username WHERE s.token=? AND s.expires>?",
                (hashlib.sha256(token.encode()).hexdigest(), time.time()),
            ).fetchone()
            return dict(row) if row else None

    def logout(self, token):
        with self.store.connect() as db:
            db.execute("DELETE FROM sessions WHERE token=?", (hashlib.sha256(token.encode()).hexdigest(),))

    def audit(self, actor, action, target, detail="", db=None):
        if db is None:
            with self.store.connect() as conn:
                return self.audit(actor, action, target, detail, db=conn)
        db.execute(
            "INSERT INTO audit(actor,action,target,detail,created_at) VALUES(?,?,?,?,?)",
            (actor, action, target, str(detail)[:2000], now()),
        )

    def review(self, run_id):
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM reviews WHERE run_id=?", (run_id,)).fetchone()
            return dict(row) if row else None

    def submit(self, run_id, confirmed=False):
        with self.store.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO reviews(run_id,status,assignee,note,updated_at,customer_confirmed) "
                "VALUES(?,'pending',NULL,'',?,?)",
                (run_id, now(), int(confirmed)),
            )
            if confirmed:
                db.execute(
                    "UPDATE reviews SET customer_confirmed=1,confirmed_revision=? WHERE run_id=? AND status IN ('pending','claimed')",
                    (self.store.revision(run_id, db), run_id),
                )

    def tickets(self, status=None, risk=None):
        with self.store.connect() as db:
            query = (
                "SELECT r.*,v.status review_status,v.assignee,v.note,h.message AS current_message "
                "FROM reviews v JOIN runs r ON r.id=v.run_id LEFT JOIN case_heads h ON h.run_id=r.id"
            )
            cursor = db.execute(
                query + (" WHERE v.status=?" if status else "") + " ORDER BY v.updated_at DESC, v.run_id DESC"
                + ("" if risk else " LIMIT 200"),
                (status,) if status else (),
            )
            results = []
            while len(results) < 200 and (batch := cursor.fetchmany(200)):
                results.extend(
                    row for row in self.store.summarize_runs(db, batch)
                    if risk is None or row["risk_level"] == risk
                )
            return results[:200]

    def decide(self, run_id, actor, status, note, db=None):
        if db is None:
            with self.store.connect() as conn:
                return self.decide(run_id, actor, status, note, db=conn)
        result = db.execute(
            "UPDATE reviews SET status=?,assignee=?,note=?,updated_at=? "
            "WHERE run_id=? AND status IN ('pending','claimed') AND (assignee IS NULL OR assignee='' OR assignee=?)",
            (status, actor, note[:1000], now(), run_id, actor),
        )
        if not result.rowcount:
            raise ValueError("工单已处理或不存在")
        self.audit(actor, status, run_id, note[:1000], db=db)

    def metrics(self):
        with self.store.connect() as db:
            statuses = [dict(r) for r in db.execute("SELECT status,COUNT(*) count FROM runs GROUP BY status")]
            events = [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind='usage'")]
            audits = [dict(r) for r in db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 50")]
            roles = [
                dict(r)
                for r in db.execute(
                    "SELECT actor,SUM(kind='model') model_calls,"
                    "SUM(kind='tool') tool_calls,SUM(kind IN ('model_error','error')) errors "
                    "FROM events GROUP BY actor HAVING model_calls>0 OR tool_calls>0 OR errors>0"
                )
            ]
            timing = list(
                db.execute(
                    "SELECT run_id,actor,kind,created_at FROM events "
                    "WHERE kind IN ('model','usage','model_error') ORDER BY id"
                )
            )
        starts, durations = {}, []
        for event in timing:
            key = (event["run_id"], event["actor"])
            stamp = datetime.fromisoformat(event["created_at"]).timestamp()
            if event["kind"] == "model":
                starts[key] = stamp
            elif key in starts:
                durations.append(max(0, (stamp - starts.pop(key)) * 1000))
        durations.sort()
        return {
            "statuses": statuses,
            "returned_tokens": sum(e.get("total_tokens", 0) or 0 for e in events),
            "roles": roles,
            "model_samples": len(durations),
            "model_p50_ms": durations[(len(durations) - 1) // 2] if durations else None,
            "model_p95_ms": durations[min(len(durations) - 1, int(len(durations) * 0.95))]
            if durations
            else None,
            "estimated_cost": None,
            "cost_note": "未配置服务商价格，不推算人民币账单",
            "audit": audits,
        }
