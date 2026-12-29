"""SQLite storage for what people enter: complaints, case decisions, the audit log and cached
explanations. Rows belong to one dataset, so regenerating data never mixes up old and new accounts."""
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS complaints (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dataset_id TEXT NOT NULL, filed_at TEXT NOT NULL,
  complainant_id TEXT NOT NULL, reported_account_id TEXT NOT NULL, txn_id TEXT NOT NULL,
  amount REAL NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL,
  UNIQUE (dataset_id, txn_id));
CREATE TABLE IF NOT EXISTS cases (
  dataset_id TEXT NOT NULL, account_id TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
  updated_at TEXT NOT NULL, updated_by TEXT NOT NULL, PRIMARY KEY (dataset_id, account_id));
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dataset_id TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TABLE IF NOT EXISTS explanations (key TEXT PRIMARY KEY, body TEXT NOT NULL);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock, self.db:
            self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def _all(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def _audit(self, ds, actor, action, target, detail):
        self.db.execute("INSERT INTO audit (dataset_id, at, actor, action, target, detail) VALUES (?,?,?,?,?,?)",
                        (ds, now(), actor, action, target, json.dumps(detail)))

    def audit(self, ds, actor, action, target, **detail):
        with self.lock, self.db:
            self._audit(ds, actor, action, target, detail)

    def audit_log(self, target=None, limit=200):
        rows = self._all("SELECT * FROM audit WHERE ? IS NULL OR target = ? ORDER BY id DESC LIMIT ?",
                         target, target, limit)
        return [dict(r, detail=json.loads(r["detail"])) for r in rows]

    # complaint and case writes share a transaction with their audit row
    def add_complaint(self, ds, actor, row):
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO complaints (dataset_id, filed_at, complainant_id, reported_account_id, txn_id, amount, "
                "category, description) VALUES (?,?,?,?,?,?,?,?)",
                (ds, now(), row["complainant_id"], row["reported_account_id"], row["txn_id"], row["amount"],
                 row["category"], row["description"]))
            cid = f"UI{cur.lastrowid:05d}"
            self._audit(ds, actor, "complaint_filed", row["reported_account_id"],
                        {"complaint_id": cid, "txn_id": row["txn_id"], "category": row["category"]})
        return cid

    def complaints(self, ds):
        rows = self._all("SELECT * FROM complaints WHERE dataset_id = ? ORDER BY id", ds)
        return [dict({k: v for k, v in r.items() if k not in ("id", "dataset_id")},
                     complaint_id=f"UI{r['id']:05d}", source="dashboard") for r in rows]

    def set_case(self, ds, actor, account, status, reason, score):
        with self.lock, self.db:
            old = self.db.execute("SELECT status FROM cases WHERE dataset_id = ? AND account_id = ?",
                                  (ds, account)).fetchone()
            self.db.execute(
                "INSERT INTO cases VALUES (?,?,?,?,?,?) ON CONFLICT (dataset_id, account_id) DO UPDATE SET "
                "status = excluded.status, reason = excluded.reason, updated_at = excluded.updated_at, "
                "updated_by = excluded.updated_by", (ds, account, status, reason, now(), actor))
            self._audit(ds, actor, "case_updated", account,
                        {"from": old["status"] if old else "new", "to": status, "reason": reason,
                         "score_at_decision": score})

    def cases(self, ds):
        return {r["account_id"]: r for r in self._all("SELECT * FROM cases WHERE dataset_id = ?", ds)}

    def cached(self, key):
        rows = self._all("SELECT body FROM explanations WHERE key = ?", key)
        return json.loads(rows[0]["body"]) if rows else None

    def cache(self, key, body):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO explanations VALUES (?,?)", (key, json.dumps(body)))
