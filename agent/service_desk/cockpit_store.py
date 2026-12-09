"""SQLite storage for the advisor cockpit.

- conversations: the thread, the agent's ticket (written once, never updated), the decision record when
  one was kept (live runs only), where it came from, and the advisor's review status.
- activity: append-only log of advisor notes, status changes (take, pass to manager, done), field
  changes and reply saves. Field changes live here, beside the agent's ticket, never inside it.
- reply_drafts: the one reply text per conversation the advisor is working on.

Hosting note: on Render the disk is ephemeral. The database file is lost on every redeploy or restart;
the demo examples are loaded again at startup, but advisor work saved on the server is gone.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEMO_BUNDLE = Path(__file__).with_name("demo_data") / "dev60_backend_checkpoint.json"
REVIEW_STATUSES = ("to_review", "taken", "with_manager", "done")
DRAFT_STATUSES = ("draft", "reviewed", "copied")  # never "sent": the cockpit does not send messages

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    dealership TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('demo_example', 'live')),
    thread TEXT NOT NULL,
    agent_ticket TEXT NOT NULL,
    decision_record TEXT,
    provenance TEXT NOT NULL,
    received_at TEXT NOT NULL,
    stored_at TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'to_review'
        CHECK (review_status IN ('to_review', 'taken', 'with_manager', 'done')),
    assigned_to TEXT,
    UNIQUE (dealership, thread_id)
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    kind TEXT NOT NULL CHECK (kind IN ('note', 'status', 'change', 'reply')),
    advisor TEXT NOT NULL,
    detail TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS activity_by_conversation ON activity (conversation_id, id);
CREATE TABLE IF NOT EXISTS reply_drafts (
    conversation_id INTEGER PRIMARY KEY REFERENCES conversations(id),
    text TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'reviewed', 'copied')),
    suggestion TEXT,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CockpitStore:
    """All cockpit reads and writes. Calls are synchronous and short; FastAPI handlers call them from
    the event loop, so writes never interleave."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(_SCHEMA)

    def close(self):
        self.db.close()

    # ---- conversations ----

    def add_conversation(self, thread, ticket, origin, provenance, decision_record=None):
        """Store a processed thread once. Returns (id, created); an existing thread is never overwritten."""
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO conversations (dealership, thread_id, origin, thread, agent_ticket, "
                "decision_record, provenance, received_at, stored_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (thread["dealership"], thread["thread_id"], origin, json.dumps(thread, ensure_ascii=False),
                 json.dumps(ticket, ensure_ascii=False),
                 None if decision_record is None else json.dumps(decision_record, ensure_ascii=False),
                 json.dumps(provenance, ensure_ascii=False), thread["now"], _now()))
        row = self.db.execute("SELECT id FROM conversations WHERE dealership = ? AND thread_id = ?",
                              (thread["dealership"], thread["thread_id"])).fetchone()
        return row["id"], cur.rowcount == 1

    def seed_demo_examples(self, bundle_path=DEMO_BUNDLE):
        """Load the saved dev examples (no model calls). Returns how many were new."""
        bundle = json.loads(Path(bundle_path).read_text())
        provenance = {k: bundle[k] for k in ("run_id", "git_commit", "run_started_at", "model", "prompt_sha256")}
        added = 0
        for ex in bundle["examples"]:
            _, created = self.add_conversation(ex["thread"], ex["ticket"], "demo_example",
                                               {**provenance, "latency_ms": ex.get("latency_ms")})
            added += created
        return added

    def conversations(self):
        return [self._decode(r) for r in self.db.execute("SELECT * FROM conversations ORDER BY id")]

    def conversation(self, conversation_id):
        row = self.db.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return self._decode(row) if row else None

    def live_runs_since(self, hours=24):
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
        return self.db.execute("SELECT COUNT(*) FROM conversations WHERE origin = 'live' AND stored_at >= ?",
                               (since,)).fetchone()[0]

    @staticmethod
    def _decode(row):
        c = dict(row)
        for k in ("thread", "agent_ticket", "decision_record", "provenance"):
            c[k] = None if c[k] is None else json.loads(c[k])
        return c

    # ---- advisor activity ----

    def log(self, conversation_id, kind, advisor, detail):
        with self.db:
            self.db.execute("INSERT INTO activity (conversation_id, kind, advisor, detail, at) VALUES (?, ?, ?, ?, ?)",
                            (conversation_id, kind, advisor, json.dumps(detail, ensure_ascii=False), _now()))

    def set_review_status(self, conversation_id, status, advisor, note=None):
        assigned = advisor if status == "taken" else None
        with self.db:
            self.db.execute("UPDATE conversations SET review_status = ?, assigned_to = ? WHERE id = ?",
                            (status, assigned, conversation_id))
        self.log(conversation_id, "status", advisor, {"status": status, "note": note})

    def activity(self, conversation_id, kind=None):
        sql, args = "SELECT * FROM activity WHERE conversation_id = ?", [conversation_id]
        if kind:
            sql, args = sql + " AND kind = ?", args + [kind]
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in self.db.execute(sql + " ORDER BY id", args)]

    def changes_by_conversation(self):
        """{conversation_id: [change, ...]} in the order they were made (for list views)."""
        out = {}
        for r in self.db.execute("SELECT * FROM activity WHERE kind = 'change' ORDER BY id"):
            out.setdefault(r["conversation_id"], []).append({**dict(r), "detail": json.loads(r["detail"])})
        return out

    # ---- reply drafts ----

    def reply_draft(self, conversation_id):
        row = self.db.execute("SELECT * FROM reply_drafts WHERE conversation_id = ?", (conversation_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["suggestion"] = None if d["suggestion"] is None else json.loads(d["suggestion"])
        return d

    def conversations_with_drafts(self):
        return {r[0] for r in self.db.execute("SELECT conversation_id FROM reply_drafts")}

    def save_reply_draft(self, conversation_id, text, status, advisor, suggestion=None):
        """Create or update the conversation's reply text. A suggestion is kept until replaced."""
        with self.db:
            self.db.execute(
                "INSERT INTO reply_drafts (conversation_id, text, status, suggestion, updated_by, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (conversation_id) DO UPDATE SET text = excluded.text, "
                "status = excluded.status, suggestion = COALESCE(excluded.suggestion, reply_drafts.suggestion), "
                "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                (conversation_id, text, status,
                 None if suggestion is None else json.dumps(suggestion, ensure_ascii=False), advisor, _now()))
        self.log(conversation_id, "reply", advisor, {"status": status, "text": text,
                                                     "from_suggestion": suggestion is not None})
        return self.reply_draft(conversation_id)
