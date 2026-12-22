"""Small persistent conversation memory backed by SQLite."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator


class Memory:
    def __init__(self, path: str | None = None) -> None:
        root = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        self.path = Path(path).expanduser() if path else root / "memory.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._pending_fact_updates: dict[str, dict[str, object]] = {}
        with self._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL CHECK(role IN ('user','assistant')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS facts (
                key TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'other',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'other',
                updated_at TEXT NOT NULL,
                archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS pending_fact_approvals (
                approval_id TEXT PRIMARY KEY,
                proposal_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_freshness_reviews (
                key TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK(status IN ('verified_current', 'needs_update')),
                note TEXT NOT NULL DEFAULT '',
                reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_revocations (
                key TEXT PRIMARY KEY,
                reason TEXT NOT NULL,
                revoked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                restored_at TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_lifecycle_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('revoked', 'restored')),
                reason TEXT NOT NULL DEFAULT '',
                occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_approval_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                approval_id TEXT NOT NULL UNIQUE,
                operation TEXT NOT NULL CHECK(operation IN ('create', 'update')),
                key TEXT NOT NULL,
                content TEXT NOT NULL,
                category TEXT NOT NULL,
                outcome TEXT NOT NULL CHECK(outcome IN ('created', 'updated', 'stale')),
                reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_rejection_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                approval_id TEXT NOT NULL UNIQUE,
                key TEXT NOT NULL,
                content TEXT NOT NULL,
                category TEXT NOT NULL,
                reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_review_decisions (
                candidate_id TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK(status IN ('keep', 'corrected', 'ignore')),
                note TEXT NOT NULL DEFAULT '',
                reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS fact_review_candidates (
                candidate_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                facts_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(facts)")}
            if "category" not in columns:
                db.execute("ALTER TABLE facts ADD COLUMN category TEXT NOT NULL DEFAULT 'other'")
            pending_rows = db.execute(
                "SELECT approval_id, proposal_json FROM pending_fact_approvals ORDER BY created_at DESC"
            ).fetchall()
            for approval_id, proposal_json in pending_rows[:20]:
                try:
                    self._pending_fact_updates[approval_id] = json.loads(proposal_json)
                except (TypeError, json.JSONDecodeError):
                    db.execute("DELETE FROM pending_fact_approvals WHERE approval_id = ?", (approval_id,))
            for approval_id, _ in pending_rows[20:]:
                db.execute("DELETE FROM pending_fact_approvals WHERE approval_id = ?", (approval_id,))

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Commit or roll back a transaction, then always release the file handle."""
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, role: str, content: str) -> None:
        if role not in {"user", "assistant"}:
            raise ValueError("unsupported role")
        with self._connection() as db:
            db.execute("INSERT INTO messages(role, content) VALUES (?, ?)", (role, content))

    def search(self, query: str, limit: int = 5) -> list[dict[str, str]]:
        """Find older conversation messages by exact text fragment."""
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise ValueError("query must contain 1 to 200 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer between 1 and 20")
        with self._connection() as db:
            rows = db.execute(
                """SELECT role, content, created_at FROM messages
                   WHERE instr(lower(content), lower(?)) > 0
                   ORDER BY id DESC LIMIT ?""",
                (query.strip(), limit),
            ).fetchall()
        return [
            {"role": role, "content": content, "created_at": created_at}
            for role, content, created_at in reversed(rows)
        ]


    def remember_fact(self, key: str, content: str, category: str = "other") -> None:
        """Persist a concise, categorized long-term fact."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if not isinstance(content, str) or not content.strip() or len(content) > 1000:
            raise ValueError("content must contain 1 to 1000 characters")
        if category not in {"goal", "preference", "experience", "person", "other"}:
            raise ValueError("category must be goal, preference, experience, person, or other")
        normalized_key, normalized_content = key.strip(), content.strip()
        with self._connection() as db:
            previous = db.execute(
                "SELECT content, category, updated_at FROM facts WHERE key = ?",
                (normalized_key,),
            ).fetchone()
            if previous is not None and previous[:2] != (normalized_content, category):
                db.execute(
                    """INSERT INTO fact_history(key, content, category, updated_at)
                       VALUES (?, ?, ?, ?)""",
                    (normalized_key, previous[0], previous[1], previous[2]),
                )
            db.execute(
                """INSERT INTO facts(key, content, category) VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET
                   content=excluded.content, category=excluded.category,
                   updated_at=CURRENT_TIMESTAMP""",
                (normalized_key, normalized_content, category),
            )

    def _store_pending_fact_approval(self, approval_id: str, proposal: dict[str, object]) -> None:
        """Persist a bounded owner-approval proposal so it survives application restarts."""
        with self._connection() as db:
            db.execute(
                "INSERT INTO pending_fact_approvals(approval_id, proposal_json) VALUES (?, ?)",
                (approval_id, json.dumps(proposal, ensure_ascii=False)),
            )
            db.execute(
                """DELETE FROM pending_fact_approvals
                   WHERE approval_id NOT IN (
                       SELECT approval_id FROM pending_fact_approvals
                       ORDER BY created_at DESC LIMIT 20
                   )"""
            )
        self._pending_fact_updates[approval_id] = proposal
        while len(self._pending_fact_updates) > 20:
            self._pending_fact_updates.pop(next(iter(self._pending_fact_updates)))

    def pending_fact_approvals(self) -> list[dict[str, object]]:
        """List outstanding owner-review proposals without changing any fact."""
        with self._connection() as db:
            rows = db.execute(
                """SELECT approval_id, proposal_json, created_at
                   FROM pending_fact_approvals ORDER BY created_at DESC LIMIT 20"""
            ).fetchall()
        proposals = []
        for approval_id, proposal_json, created_at in rows:
            try:
                proposal = json.loads(proposal_json)
            except (TypeError, json.JSONDecodeError):
                continue
            proposals.append({"approval_id": approval_id, **proposal, "created_at": created_at})
        return proposals

    def prepare_fact_update(
        self, key: str, content: str, category: str | None = None
    ) -> dict[str, object]:
        """Stage a fact update; no database content is changed until owner approval."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if not isinstance(content, str) or not content.strip() or len(content) > 1000:
            raise ValueError("content must contain 1 to 1000 characters")
        if category is not None and category not in {"goal", "preference", "experience", "person", "other"}:
            raise ValueError("unsupported fact category")
        current = self.get_fact(key)
        if current is None:
            raise ValueError("fact key does not exist; this command only updates existing facts")
        proposed_category = category or current["category"]
        proposed_content = content.strip()
        if (proposed_content, proposed_category) == (current["content"], current["category"]):
            raise ValueError("proposed fact is identical to the current fact")
        approval_id = secrets.token_urlsafe(9)
        pending = {
            "key": current["key"],
            "expected_content": current["content"],
            "expected_category": current["category"],
            "expected_updated_at": current["updated_at"],
            "content": proposed_content,
            "category": proposed_category,
        }
        self._store_pending_fact_approval(approval_id, pending)
        return {
            "approval_id": approval_id,
            "current": current,
            "proposed": {
                "key": current["key"],
                "content": proposed_content,
                "category": proposed_category,
            },
        }

    def prepare_fact_create(self, key: str, content: str, category: str = "other") -> dict[str, object]:
        """Stage a new fact; it remains absent until the owner approves the proposal."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if not isinstance(content, str) or not content.strip() or len(content) > 1000:
            raise ValueError("content must contain 1 to 1000 characters")
        if category not in {"goal", "preference", "experience", "person", "other"}:
            raise ValueError("unsupported fact category")
        normalized_key, normalized_content = key.strip(), content.strip()
        if self.get_fact(normalized_key) is not None:
            raise ValueError("fact key already exists; use prepare_fact_update")
        approval_id = secrets.token_urlsafe(9)
        pending = {
            "key": normalized_key,
            "expected_content": None,
            "expected_category": None,
            "expected_updated_at": None,
            "content": normalized_content,
            "category": category,
            "operation": "create",
        }
        self._store_pending_fact_approval(approval_id, pending)
        return {
            "approval_id": approval_id,
            "current": None,
            "proposed": {"key": normalized_key, "content": normalized_content, "category": category},
        }

    def approve_fact_update(self, approval_id: str) -> dict[str, object]:
        """Apply one staged change and atomically record its approval outcome."""
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise ValueError("approval id is required")
        normalized_id = approval_id.strip()
        pending = self._pending_fact_updates.pop(normalized_id, None)
        if pending is None:
            return {"status": "invalid_or_used"}
        operation = "create" if pending.get("operation") == "create" else "update"
        result_status = "stale"
        with self._connection() as db:
            row = db.execute(
                "SELECT content, category, updated_at FROM facts WHERE key = ?",
                (pending["key"],),
            ).fetchone()
            if operation == "create":
                if row is None:
                    db.execute(
                        "INSERT INTO facts(key, content, category) VALUES (?, ?, ?)",
                        (pending["key"], pending["content"], pending["category"]),
                    )
                    result_status = "created"
            elif row is not None and row == (
                pending["expected_content"],
                pending["expected_category"],
                pending["expected_updated_at"],
            ):
                db.execute(
                    """INSERT INTO fact_history(key, content, category, updated_at)
                       VALUES (?, ?, ?, ?)""",
                    (pending["key"], row[0], row[1], row[2]),
                )
                db.execute(
                    """UPDATE facts SET content = ?, category = ?, updated_at = CURRENT_TIMESTAMP
                       WHERE key = ?""",
                    (pending["content"], pending["category"], pending["key"]),
                )
                result_status = "updated"
            db.execute(
                "DELETE FROM pending_fact_approvals WHERE approval_id = ?",
                (normalized_id,),
            )
            db.execute(
                """INSERT INTO fact_approval_history(
                       approval_id, operation, key, content, category, outcome
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    normalized_id,
                    operation,
                    pending["key"],
                    pending["content"],
                    pending["category"],
                    result_status,
                ),
            )
        return {
            "status": result_status,
            "key": pending["key"],
            "content": pending["content"],
            "category": pending["category"],
        }

    def reject_fact_approval(self, approval_id: str) -> dict[str, object]:
        """Reject one pending memory proposal and persist the owner's decision."""
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise ValueError("approval id is required")
        normalized_id = approval_id.strip()
        pending = self._pending_fact_updates.pop(normalized_id, None)
        if pending is None:
            return {"status": "invalid_or_used"}
        with self._connection() as db:
            row = db.execute(
                "SELECT approval_id FROM pending_fact_approvals WHERE approval_id = ?",
                (normalized_id,),
            ).fetchone()
            if row is None:
                return {"status": "invalid_or_used"}
            db.execute(
                "DELETE FROM pending_fact_approvals WHERE approval_id = ?",
                (normalized_id,),
            )
            db.execute(
                """INSERT INTO fact_rejection_history(approval_id, key, content, category)
                   VALUES (?, ?, ?, ?)""",
                (normalized_id, pending["key"], pending["content"], pending["category"]),
            )
        return {
            "status": "rejected",
            "key": pending["key"],
            "content": pending["content"],
            "category": pending["category"],
        }

    def fact_approval_history(self, limit: int = 50) -> list[dict[str, str]]:
        """List durable outcomes of owner-approved memory proposals."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        with self._connection() as db:
            rows = db.execute(
                """SELECT approval_id, operation, key, content, category, outcome, reviewed_at
                   FROM (
                       SELECT approval_id, operation, key, content, category, outcome, reviewed_at, id AS sort_id
                       FROM fact_approval_history
                       UNION ALL
                       SELECT approval_id, 'reject' AS operation, key, content, category,
                              'rejected' AS outcome, reviewed_at, id AS sort_id
                       FROM fact_rejection_history
                   )
                   ORDER BY reviewed_at DESC, sort_id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {
                "approval_id": row[0],
                "operation": row[1],
                "key": row[2],
                "content": row[3],
                "category": row[4],
                "outcome": row[5],
                "reviewed_at": row[6],
            }
            for row in rows
        ]

    def fact_history(self, key: str, limit: int = 20) -> list[dict[str, str]]:
        """Return prior versions of one fact, newest archived version first."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        with self._connection() as db:
            rows = db.execute(
                """SELECT key, content, category, updated_at, archived_at
                   FROM fact_history WHERE key = ? ORDER BY id DESC LIMIT ?""",
                (key.strip(), limit),
            ).fetchall()
        return [
            {
                "key": fact_key,
                "content": content,
                "category": category,
                "updated_at": updated_at,
                "archived_at": archived_at,
            }
            for fact_key, content, category, updated_at, archived_at in rows
        ]

    def fact_timeline(self, key: str, limit: int = 100) -> list[dict[str, object]]:
        """Combine durable fact versions, approvals, owner reviews, and lifecycle events."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer between 1 and 200")
        normalized_key = key.strip()
        events: list[dict[str, object]] = []
        current = self.get_fact(normalized_key)
        if current is not None:
            events.append({
                "event": "current_fact",
                "occurred_at": current.get("updated_at", ""),
                "content": current.get("content", ""),
                "category": current.get("category", ""),
                "note": "当前有效版本",
            })
        with self._connection() as db:
            history = db.execute(
                """SELECT content, category, updated_at, archived_at FROM fact_history
                   WHERE key = ? ORDER BY id DESC LIMIT ?""",
                (normalized_key, limit),
            ).fetchall()
            approvals = db.execute(
                """SELECT approval_id, operation, content, category, outcome, reviewed_at
                   FROM fact_approval_history WHERE key = ?
                   ORDER BY id DESC LIMIT ?""",
                (normalized_key, limit),
            ).fetchall()
            lifecycle = db.execute(
                """SELECT action, reason, occurred_at FROM fact_lifecycle_history
                   WHERE key = ? ORDER BY id DESC LIMIT ?""",
                (normalized_key, limit),
            ).fetchall()
            freshness = db.execute(
                """SELECT status, note, reviewed_at FROM fact_freshness_reviews
                   WHERE key = ?""",
                (normalized_key,),
            ).fetchone()
            decisions = db.execute(
                """SELECT d.candidate_id, d.status, d.note, d.reviewed_at, c.facts_json
                   FROM fact_review_decisions d
                   JOIN fact_review_candidates c ON c.candidate_id = d.candidate_id
                   ORDER BY d.reviewed_at DESC LIMIT ?""",
                (limit * 5,),
            ).fetchall()
        for content, category, updated_at, archived_at in history:
            events.append({
                "event": "archived_version", "occurred_at": archived_at,
                "content": content, "category": category,
                "note": f"原更新时间={updated_at}",
            })
        for approval_id, operation, content, category, outcome, reviewed_at in approvals:
            events.append({
                "event": "owner_approval", "occurred_at": reviewed_at,
                "content": content, "category": category,
                "note": f"{operation}/{outcome}；审批ID={approval_id}",
            })
        for action, reason, occurred_at in lifecycle:
            events.append({
                "event": f"fact_{action}", "occurred_at": occurred_at,
                "note": reason,
            })
        if freshness is not None:
            events.append({
                "event": "freshness_review", "occurred_at": freshness[2],
                "note": f"{freshness[0]}；{freshness[1]}",
            })
        for candidate_id, status, note, reviewed_at, facts_json in decisions:
            try:
                snapshot = json.loads(facts_json)
            except (TypeError, json.JSONDecodeError):
                continue
            if any(item.get("key") == normalized_key for item in snapshot if isinstance(item, dict)):
                events.append({
                    "event": "conflict_review", "occurred_at": reviewed_at,
                    "note": f"{status}；候选ID={candidate_id}；{note}",
                })
        events.sort(key=lambda item: str(item.get("occurred_at", "")), reverse=True)
        return events[:limit]

    def review_fact_freshness(
        self, key: str, status: str, note: str = ""
    ) -> dict[str, str]:
        """Record an owner's explicit freshness review without changing fact content."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if status not in {"verified_current", "needs_update"}:
            raise ValueError("status must be verified_current or needs_update")
        if not isinstance(note, str) or len(note) > 500:
            raise ValueError("note must be a string of at most 500 characters")
        normalized_key = key.strip()
        with self._connection() as db:
            exists = db.execute(
                """SELECT 1 FROM facts WHERE key = ? AND NOT EXISTS (
                       SELECT 1 FROM fact_revocations r
                       WHERE r.key = facts.key AND r.restored_at IS NULL
                   )""",
                (normalized_key,),
            ).fetchone()
            if exists is None:
                raise ValueError("active fact does not exist")
            db.execute(
                """INSERT INTO fact_freshness_reviews(key, status, note, reviewed_at)
                   VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(key) DO UPDATE SET status=excluded.status,
                   note=excluded.note, reviewed_at=CURRENT_TIMESTAMP""",
                (normalized_key, status, note.strip()),
            )
        return {"key": normalized_key, "status": status, "note": note.strip()}

    def stale_facts(self, days: int = 180, limit: int = 50) -> list[dict[str, str]]:
        """List active facts not updated or owner-reviewed within the given age."""
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
            raise ValueError("days must be an integer between 1 and 3650")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        with self._connection() as db:
            rows = db.execute(
                """SELECT f.key, f.content, f.category, f.updated_at,
                          COALESCE(r.reviewed_at, f.updated_at) AS freshness_at,
                          r.status, r.note
                   FROM facts f
                   LEFT JOIN fact_freshness_reviews r ON r.key = f.key
                   WHERE NOT EXISTS (
                       SELECT 1 FROM fact_revocations x
                       WHERE x.key = f.key AND x.restored_at IS NULL
                   )
                   AND (r.status = 'needs_update'
                        OR datetime(COALESCE(r.reviewed_at, f.updated_at)) <= datetime('now', ?))
                   ORDER BY freshness_at ASC, f.key LIMIT ?""",
                (f"-{days} days", limit),
            ).fetchall()
        return [
            {"key": row[0], "content": row[1], "category": row[2],
             "updated_at": row[3], "freshness_at": row[4],
             "review_status": row[5] or "unreviewed", "review_note": row[6] or ""}
            for row in rows
        ]

    def revoke_fact(self, key: str, reason: str) -> dict[str, str]:
        """Hide a durable fact from normal knowledge retrieval without deleting it."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
            raise ValueError("revocation reason must contain 1 to 500 characters")
        normalized_key = key.strip()
        normalized_reason = reason.strip()
        with self._connection() as db:
            fact = db.execute(
                "SELECT key FROM facts WHERE key = ?", (normalized_key,)
            ).fetchone()
            if fact is None:
                raise ValueError("fact does not exist")
            existing = db.execute(
                "SELECT restored_at FROM fact_revocations WHERE key = ?",
                (normalized_key,),
            ).fetchone()
            if existing is not None and existing[0] is None:
                raise ValueError("fact is already revoked")
            db.execute(
                """INSERT INTO fact_revocations(key, reason, revoked_at, restored_at)
                   VALUES (?, ?, CURRENT_TIMESTAMP, NULL)
                   ON CONFLICT(key) DO UPDATE SET reason=excluded.reason,
                   revoked_at=CURRENT_TIMESTAMP, restored_at=NULL""",
                (normalized_key, normalized_reason),
            )
            db.execute(
                "INSERT INTO fact_lifecycle_history(key, action, reason) VALUES (?, 'revoked', ?)",
                (normalized_key, normalized_reason),
            )
        return {"key": normalized_key, "reason": normalized_reason, "status": "revoked"}

    def restore_fact(self, key: str) -> dict[str, str]:
        """Restore a previously revoked fact after explicit owner action."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        normalized_key = key.strip()
        with self._connection() as db:
            row = db.execute(
                "SELECT reason FROM fact_revocations WHERE key = ? AND restored_at IS NULL",
                (normalized_key,),
            ).fetchone()
            if row is None:
                raise ValueError("fact is not currently revoked")
            db.execute(
                "UPDATE fact_revocations SET restored_at=CURRENT_TIMESTAMP WHERE key = ?",
                (normalized_key,),
            )
            db.execute(
                "INSERT INTO fact_lifecycle_history(key, action, reason) VALUES (?, 'restored', ?)",
                (normalized_key, row[0]),
            )
        return {"key": normalized_key, "status": "restored"}

    def list_revoked_facts(self, limit: int = 50) -> list[dict[str, str]]:
        """List revoked facts and their latest revocation metadata for owner review."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        with self._connection() as db:
            rows = db.execute(
                """SELECT f.key, f.content, f.category, r.reason, r.revoked_at
                   FROM fact_revocations r JOIN facts f ON f.key = r.key
                   WHERE r.restored_at IS NULL
                   ORDER BY r.revoked_at DESC, f.key LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {"key": row[0], "content": row[1], "category": row[2],
             "reason": row[3], "revoked_at": row[4]}
            for row in rows
        ]

    def fact_lifecycle_history(self, key: str, limit: int = 50) -> list[dict[str, str]]:
        """Return append-only revoke/restore events for one fact."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        with self._connection() as db:
            rows = db.execute(
                """SELECT action, reason, occurred_at FROM fact_lifecycle_history
                   WHERE key = ? ORDER BY id DESC LIMIT ?""",
                (key.strip(), limit),
            ).fetchall()
        return [{"action": row[0], "reason": row[1], "occurred_at": row[2]} for row in rows]

    def get_fact(self, key: str) -> dict[str, str] | None:
        """Return one durable fact by its exact key, without modifying memory."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        with self._connection() as db:
            row = db.execute(
                """SELECT facts.key, facts.content, facts.category, facts.updated_at,
                          freshness.reviewed_at, freshness.status
                   FROM facts LEFT JOIN fact_freshness_reviews freshness ON freshness.key = facts.key
                   WHERE facts.key = ? AND NOT EXISTS (
                       SELECT 1 FROM fact_revocations r
                       WHERE r.key = facts.key AND r.restored_at IS NULL
                   )""",
                (key.strip(),),
            ).fetchone()
        if row is None:
            return None
        fact_key, content, category, updated_at = row[:4]
        return {
            "key": fact_key,
            "content": content,
            "category": category,
            "updated_at": updated_at,
            "reviewed_at": row[4] or "",
            "review_status": row[5] or "unreviewed",
        }

    def search_facts(
        self, query: str, limit: int = 10, category: str | None = None
    ) -> list[dict[str, str]]:
        """Search durable facts by key or content."""
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise ValueError("query must contain 1 to 200 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer between 1 and 20")
        if category is not None and category not in {"goal", "preference", "experience", "person", "other"}:
            raise ValueError("unsupported fact category")
        with self._connection() as db:
            rows = db.execute(
                """SELECT facts.key, facts.content, facts.category, facts.updated_at,
                          freshness.reviewed_at, freshness.status
                   FROM facts LEFT JOIN fact_freshness_reviews freshness ON freshness.key = facts.key
                   WHERE (instr(lower(facts.key), lower(?)) > 0
                      OR instr(lower(facts.content), lower(?)) > 0)
                      AND (? IS NULL OR facts.category = ?)
                      AND NOT EXISTS (
                          SELECT 1 FROM fact_revocations r
                          WHERE r.key = facts.key AND r.restored_at IS NULL
                      )
                   ORDER BY facts.updated_at DESC, facts.key LIMIT ?""",
                (query.strip(), query.strip(), category, category, limit),
            ).fetchall()
        return [
            {"key": row[0], "content": row[1], "category": row[2], "updated_at": row[3],
             "reviewed_at": row[4] or "", "review_status": row[5] or "unreviewed"}
            for row in rows
        ]

    def list_facts(
        self, limit: int = 20, category: str | None = None
    ) -> list[dict[str, str]]:
        """List the most recently updated durable facts, optionally by category."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        if category is not None and category not in {"goal", "preference", "experience", "person", "other"}:
            raise ValueError("unsupported fact category")
        with self._connection() as db:
            rows = db.execute(
                """SELECT facts.key, facts.content, facts.category, facts.updated_at,
                          freshness.reviewed_at, freshness.status
                   FROM facts LEFT JOIN fact_freshness_reviews freshness ON freshness.key = facts.key
                   WHERE (? IS NULL OR facts.category = ?)
                   AND NOT EXISTS (
                       SELECT 1 FROM fact_revocations r
                       WHERE r.key = facts.key AND r.restored_at IS NULL
                   )
                   ORDER BY facts.updated_at DESC, facts.key LIMIT ?""",
                (category, category, limit),
            ).fetchall()
        return [
            {"key": row[0], "content": row[1], "category": row[2], "updated_at": row[3],
             "reviewed_at": row[4] or "", "review_status": row[5] or "unreviewed"}
            for row in rows
        ]

    def related_facts(self, key: str, limit: int = 5) -> list[dict[str, object]]:
        """Find explainable read-only links using shared topic words in keys/content."""
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise ValueError("key must contain 1 to 80 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer between 1 and 20")
        source = self.get_fact(key)
        if source is None:
            return []
        tokenize = lambda value: set(re.findall(r"[^\W_]+", value.casefold()))
        source_key = tokenize(source["key"])
        source_content = tokenize(source["content"])
        results: list[dict[str, object]] = []
        for fact in self.list_facts(limit=100):
            if fact["key"] == source["key"]:
                continue
            shared_key = sorted(source_key & tokenize(fact["key"]))
            shared_content = sorted(source_content & tokenize(fact["content"]))
            overlap = len(shared_key) + len(shared_content)
            if not overlap:
                continue
            results.append({
                **fact,
                "relation": "same_category_topic" if fact["category"] == source["category"] else "shared_terms",
                "shared_key_terms": shared_key,
                "shared_content_terms": shared_content,
                "score": overlap,
            })
        results.sort(key=lambda item: (-int(item["score"]), item["key"]))
        return results[:limit]

    def compare_facts(self, first_key: str, second_key: str) -> dict[str, object]:
        """Compare two explicitly selected facts and flag differing same-category values."""
        for key in (first_key, second_key):
            if not isinstance(key, str) or not key.strip() or len(key) > 80:
                raise ValueError("keys must contain 1 to 80 characters")
        if first_key.strip() == second_key.strip():
            raise ValueError("two different fact keys are required")
        first = self.get_fact(first_key)
        second = self.get_fact(second_key)
        if first is None or second is None:
            missing = [
                key for key, fact in ((first_key.strip(), first), (second_key.strip(), second))
                if fact is None
            ]
            return {"first": first, "second": second, "missing": missing, "potential_conflict": False}
        first_topic = set(re.findall(r"[^\W_]+", first["key"].casefold()))
        second_topic = set(re.findall(r"[^\W_]+", second["key"].casefold()))
        same_topic = bool(first_topic & second_topic)
        same_category = first["category"] == second["category"]
        different_content = (
            " ".join(first["content"].casefold().split())
            != " ".join(second["content"].casefold().split())
        )
        potential_conflict = same_topic and same_category and different_content
        return {
            "first": first,
            "second": second,
            "missing": [],
            "same_topic": same_topic,
            "same_category": same_category,
            "potential_conflict": potential_conflict,
        }

    def fact_conflict_decision(self, first_key: str, second_key: str) -> dict[str, str] | None:
        """Return an owner's decision only when it matches the exact current fact snapshots."""
        comparison = self.compare_facts(first_key, second_key)
        if not comparison.get("potential_conflict"):
            return None
        facts = [comparison["first"], comparison["second"]]
        identity = {
            "kind": "potential_conflict",
            "facts": sorted(
                (fact["key"], fact["content"], fact["category"]) for fact in facts
            ),
        }
        candidate_id = hashlib.sha256(
            json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:12]
        with self._connection() as db:
            row = db.execute(
                """SELECT status, note, reviewed_at FROM fact_review_decisions
                   WHERE candidate_id = ?""",
                (candidate_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "candidate_id": candidate_id,
            "status": row[0],
            "note": row[1],
            "reviewed_at": row[2],
        }

    def fact_review(self, limit: int = 50) -> list[dict[str, object]]:
        """Return unreviewed duplicate and same-topic fact candidates."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        facts = self.list_facts(limit=100)
        candidates: list[dict[str, object]] = []
        for group in self.find_fact_duplicates():
            candidates.append({"kind": "duplicate", "label": "内容重复候选", "facts": group,
                               "reason": "内容忽略大小写和多余空白后完全相同"})
        duplicate_pairs = {frozenset(item["key"] for item in c["facts"]) for c in candidates}
        for index, first in enumerate(facts):
            first_tokens = set(re.findall(r"[^\W_]+", first["key"].casefold()))
            for second in facts[index + 1:]:
                if first["category"] != second["category"] or frozenset((first["key"], second["key"])) in duplicate_pairs:
                    continue
                second_tokens = set(re.findall(r"[^\W_]+", second["key"].casefold()))
                if not first_tokens.intersection(second_tokens):
                    continue
                if " ".join(first["content"].casefold().split()) == " ".join(second["content"].casefold().split()):
                    continue
                candidates.append({"kind": "potential_conflict", "label": "同主题潜在冲突",
                    "facts": [first, second],
                    "reason": "key 存在共同主题词、分类相同，但内容不同；需要主人判断是否矛盾"})
        for candidate in candidates:
            identity = {"kind": candidate["kind"], "facts": sorted(
                (fact["key"], fact["content"], fact["category"]) for fact in candidate["facts"])}
            candidate["candidate_id"] = hashlib.sha256(
                json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()[:12]
        with self._connection() as db:
            for candidate in candidates:
                db.execute(
                    """INSERT OR IGNORE INTO fact_review_candidates(candidate_id, kind, facts_json)
                       VALUES (?, ?, ?)""",
                    (
                        candidate["candidate_id"],
                        candidate["kind"],
                        json.dumps(candidate["facts"], ensure_ascii=False, sort_keys=True),
                    ),
                )
            reviewed = {row[0] for row in db.execute("SELECT candidate_id FROM fact_review_decisions").fetchall()}
        return [item for item in candidates if item["candidate_id"] not in reviewed][:limit]

    def record_fact_review_decision(self, candidate_id: str, status: str, note: str = "") -> dict[str, str]:
        """Persist an owner decision against its durable candidate snapshot."""
        if not isinstance(candidate_id, str) or not re.fullmatch(r"[0-9a-f]{12}", candidate_id):
            raise ValueError("candidate_id must be a 12-character review id")
        if status not in {"keep", "corrected", "ignore"}:
            raise ValueError("status must be keep, corrected, or ignore")
        if not isinstance(note, str) or len(note) > 500:
            raise ValueError("note must be a string of at most 500 characters")
        with self._connection() as db:
            row = db.execute(
                "SELECT facts_json FROM fact_review_candidates WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()
            if row is None:
                raise ValueError("review candidate snapshot does not exist")
            if db.execute(
                "SELECT 1 FROM fact_review_decisions WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone():
                raise ValueError("review candidate was already handled")
            candidate_facts = json.loads(row[0])
            if status == "corrected":
                changed = False
                for fact in candidate_facts:
                    current = db.execute(
                        "SELECT content, category FROM facts WHERE key = ?",
                        (fact["key"],),
                    ).fetchone()
                    if current != (fact["content"], fact["category"]):
                        changed = True
                        break
                if not changed:
                    raise ValueError(
                        "cannot mark corrected: candidate facts are unchanged; "
                        "use /fact-propose and /fact-approve first"
                    )
            db.execute("""INSERT INTO fact_review_decisions(candidate_id, status, note)
                VALUES (?, ?, ?) ON CONFLICT(candidate_id) DO UPDATE SET
                status=excluded.status, note=excluded.note, reviewed_at=CURRENT_TIMESTAMP""",
                (candidate_id, status, note.strip()))
        return {"candidate_id": candidate_id, "status": status, "note": note.strip()}

    def fact_review_decisions(self, limit: int = 50) -> list[dict[str, str]]:
        """List recent owner review decisions without changing facts."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        with self._connection() as db:
            rows = db.execute("""SELECT candidate_id, status, note, reviewed_at
                FROM fact_review_decisions ORDER BY reviewed_at DESC, candidate_id LIMIT ?""", (limit,)).fetchall()
        return [{"candidate_id": row[0], "status": row[1], "note": row[2], "reviewed_at": row[3]} for row in rows]

    def find_fact_duplicates(self) -> list[list[dict[str, str]]]:
        """Find exact duplicate fact contents, ignoring case and repeated whitespace."""
        with self._connection() as db:
            rows = db.execute(
                """SELECT key, content, category, updated_at FROM facts
                   WHERE NOT EXISTS (
                       SELECT 1 FROM fact_revocations r
                       WHERE r.key = facts.key AND r.restored_at IS NULL
                   ) ORDER BY key"""
            ).fetchall()
        groups: dict[str, list[dict[str, str]]] = {}
        for key, content, category, updated_at in rows:
            normalized = " ".join(content.casefold().split())
            groups.setdefault(normalized, []).append({
                "key": key,
                "content": content,
                "category": category,
                "updated_at": updated_at,
            })
        return [items for items in groups.values() if len(items) > 1]

    def fact_stats(self) -> dict[str, int]:
        """Return counts of current durable facts by category and archived versions."""
        categories = ("goal", "preference", "experience", "person", "other")
        with self._connection() as db:
            rows = db.execute(
                """SELECT category, COUNT(*) FROM facts
                   WHERE NOT EXISTS (
                       SELECT 1 FROM fact_revocations r
                       WHERE r.key = facts.key AND r.restored_at IS NULL
                   ) GROUP BY category"""
            ).fetchall()
            history_total = db.execute("SELECT COUNT(*) FROM fact_history").fetchone()[0]
        counts = {category: 0 for category in categories}
        counts.update({category: count for category, count in rows})
        counts["total"] = sum(counts.values())
        counts["history_total"] = history_total
        return counts

    def recent(self, limit: int = 20) -> list[dict[str, str]]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer between 0 and 100")
        if not 0 <= limit <= 100:
            raise ValueError("limit must be an integer between 0 and 100")
        if limit == 0:
            return []
        with self._connection() as db:
            rows = db.execute(
                "SELECT role, content FROM messages ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{"role": role, "content": content} for role, content in reversed(rows)]

    def recent_context(self, max_messages: int = 20, max_chars: int = 12000) -> list[dict[str, str]]:
        """Return a bounded, chronological suffix of conversation history.

        The character budget is a predictable cross-provider approximation,
        not a tokenizer-level token guarantee. The newest message is retained
        even when it alone exceeds the budget; in that case its tail is kept.
        """
        if isinstance(max_messages, bool) or not isinstance(max_messages, int) or not 1 <= max_messages <= 100:
            raise ValueError("max_messages must be an integer between 1 and 100")
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 100 <= max_chars <= 100000:
            raise ValueError("max_chars must be an integer between 100 and 100000")
        with self._connection() as db:
            rows = db.execute(
                "SELECT role, content FROM messages ORDER BY id DESC LIMIT ?",
                (max_messages,),
            ).fetchall()
        newest_first = [{"role": role, "content": content} for role, content in rows]
        selected = []
        used = 0
        for item in newest_first:
            cost = len(item["content"]) + len(item["role"]) + 4
            if not selected and cost > max_chars:
                marker = "[较早内容已省略]\n"
                keep = max(0, max_chars - len(marker) - len(item["role"]) - 4)
                selected.append({"role": item["role"], "content": marker + item["content"][-keep:] if keep else marker})
                break
            if used + cost > max_chars:
                break
            selected.append(item)
            used += cost
        return list(reversed(selected))
