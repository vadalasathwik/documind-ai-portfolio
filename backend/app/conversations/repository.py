"""Versioned SQLite storage for local conversations, independent of document metadata."""

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def now() -> str:
    return datetime.now(UTC).isoformat()


class ConversationRepository:
    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def initialize(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            applied = {int(r[0]) for r in db.execute("SELECT version FROM schema_migrations")}
            if 1 not in applied:
                db.executescript(f"""
                BEGIN IMMEDIATE;
                CREATE TABLE local_profiles(id TEXT PRIMARY KEY, label TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE conversations(
                  id TEXT NOT NULL, owner_id TEXT NOT NULL REFERENCES local_profiles(id) ON DELETE CASCADE,
                  assistant TEXT NOT NULL CHECK(assistant IN ('general','document')), title TEXT NOT NULL,
                  state_json TEXT NOT NULL, preferences_json TEXT NOT NULL DEFAULT '{{}}', draft TEXT NOT NULL DEFAULT '',
                  status TEXT NOT NULL CHECK(status IN ('pending','streaming','completed','stopped','interrupted','failed')),
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(owner_id, assistant, id));
                CREATE TABLE messages(
                  id TEXT NOT NULL, owner_id TEXT NOT NULL, assistant TEXT NOT NULL, conversation_id TEXT NOT NULL,
                  parent_id TEXT, role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL,
                  state TEXT, created_at TEXT NOT NULL, payload_json TEXT NOT NULL,
                  PRIMARY KEY(owner_id, assistant, conversation_id, id),
                  FOREIGN KEY(owner_id, assistant, conversation_id) REFERENCES conversations(owner_id, assistant, id) ON DELETE CASCADE,
                  FOREIGN KEY(owner_id, assistant, conversation_id, parent_id) REFERENCES messages(owner_id, assistant, conversation_id, id) DEFERRABLE INITIALLY DEFERRED);
                CREATE INDEX messages_parent ON messages(owner_id, assistant, conversation_id, parent_id);
                CREATE TABLE document_selections(owner_id TEXT NOT NULL, assistant TEXT NOT NULL, conversation_id TEXT NOT NULL, document_id TEXT NOT NULL,
                  PRIMARY KEY(owner_id, assistant, conversation_id, document_id),
                  FOREIGN KEY(owner_id, assistant, conversation_id) REFERENCES conversations(owner_id, assistant, id) ON DELETE CASCADE);
                CREATE TABLE conversation_preferences(owner_id TEXT NOT NULL, assistant TEXT NOT NULL, conversation_id TEXT NOT NULL,
                  preferences_json TEXT NOT NULL, updated_at TEXT NOT NULL,
                  PRIMARY KEY(owner_id, assistant, conversation_id),
                  FOREIGN KEY(owner_id, assistant, conversation_id) REFERENCES conversations(owner_id, assistant, id) ON DELETE CASCADE);
                CREATE TABLE message_branches(id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id TEXT NOT NULL, assistant TEXT NOT NULL, conversation_id TEXT NOT NULL,
                  parent_message_id TEXT, child_message_id TEXT NOT NULL, selected INTEGER NOT NULL DEFAULT 0 CHECK(selected IN (0,1)),
                  FOREIGN KEY(owner_id, assistant, conversation_id) REFERENCES conversations(owner_id, assistant, id) ON DELETE CASCADE,
                  FOREIGN KEY(owner_id, assistant, conversation_id, parent_message_id) REFERENCES messages(owner_id, assistant, conversation_id, id) DEFERRABLE INITIALLY DEFERRED,
                  FOREIGN KEY(owner_id, assistant, conversation_id, child_message_id) REFERENCES messages(owner_id, assistant, conversation_id, id) DEFERRABLE INITIALLY DEFERRED);
                CREATE TABLE citations(id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id TEXT NOT NULL, assistant TEXT NOT NULL, conversation_id TEXT NOT NULL,
                  message_id TEXT NOT NULL, citation_json TEXT NOT NULL,
                  FOREIGN KEY(owner_id, assistant, conversation_id) REFERENCES conversations(owner_id, assistant, id) ON DELETE CASCADE,
                  FOREIGN KEY(owner_id, assistant, conversation_id, message_id) REFERENCES messages(owner_id, assistant, conversation_id, id) DEFERRABLE INITIALLY DEFERRED);
                CREATE TABLE usage_records(id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, assistant TEXT NOT NULL, conversation_id TEXT NOT NULL,
                  request_id TEXT NOT NULL, metrics_json TEXT NOT NULL, created_at TEXT NOT NULL,
                  UNIQUE(owner_id, request_id),
                  FOREIGN KEY(owner_id, assistant, conversation_id) REFERENCES conversations(owner_id, assistant, id) ON DELETE CASCADE);
                CREATE INDEX conversations_recent ON conversations(owner_id, assistant, updated_at DESC);
                CREATE TABLE import_records(owner_id TEXT NOT NULL REFERENCES local_profiles(id) ON DELETE CASCADE,
                  import_key TEXT NOT NULL, imported_at TEXT NOT NULL, conversation_count INTEGER NOT NULL,
                  PRIMARY KEY(owner_id, import_key));
                CREATE TABLE request_dedup(owner_id TEXT NOT NULL REFERENCES local_profiles(id) ON DELETE CASCADE,
                  request_key TEXT NOT NULL, assistant TEXT NOT NULL, conversation_id TEXT NOT NULL, created_at TEXT NOT NULL,
                  PRIMARY KEY(owner_id, request_key),
                  FOREIGN KEY(owner_id, assistant, conversation_id) REFERENCES conversations(owner_id, assistant, id) ON DELETE CASCADE);
                INSERT INTO schema_migrations VALUES(1, '{now()}');
                COMMIT;
                """)
            if 2 not in applied:
                migration = Path(__file__).with_name("migrations") / "002_durable_quota_ledger.up.sql"
                db.executescript(migration.read_text(encoding="utf-8"))
            for active in db.execute("SELECT owner_id,assistant,id,state_json FROM conversations WHERE status IN ('pending','streaming')").fetchall():
                tree = json.loads(active["state_json"])
                for node in tree.get("nodes", {}).values():
                    if node.get("state") == "streaming":
                        node["state"] = "stopped"
                db.execute("UPDATE conversations SET state_json=?,status='interrupted',updated_at=? WHERE owner_id=? AND assistant=? AND id=?",
                           (json.dumps(tree, ensure_ascii=False), now(), active["owner_id"], active["assistant"], active["id"]))
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    @staticmethod
    def _quota_stamp(value: datetime) -> str:
        return value.astimezone(UTC).isoformat(timespec="seconds")

    def reserve_quota_request(self, owner_id: str, request_id: str, window_start: datetime, daily_limit: int) -> str:
        start = self._quota_stamp(window_start)
        stamp = now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT window_start FROM quota_requests WHERE owner_id=? AND request_id=?", (owner_id, request_id)).fetchone()
            if prior:
                return "duplicate"
            db.execute("INSERT OR IGNORE INTO quota_windows(owner_id,window_start,created_at,updated_at) VALUES(?,?,?,?)", (owner_id, start, stamp, stamp))
            changed = db.execute("UPDATE quota_windows SET requests_used=requests_used+1,updated_at=? WHERE owner_id=? AND window_start=? AND requests_used < ?",
                                 (stamp, owner_id, start, daily_limit)).rowcount
            if not changed:
                return "exceeded"
            db.execute("INSERT INTO quota_requests(owner_id,request_id,window_start,status,admitted_at,updated_at) VALUES(?,?,?,'admitted',?,?)",
                       (owner_id, request_id, start, stamp, stamp))
        return "reserved"

    def reserve_quota_tokens(self, owner_id: str, request_id: str, reservation_id: str, estimated_input: int,
                             reserved_output: int, daily_limit: int) -> str:
        amount = max(0, estimated_input) + max(0, reserved_output)
        stamp = now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT owner_id,request_id,estimated_input_tokens,reserved_output_tokens FROM quota_reservations WHERE reservation_id=?", (reservation_id,)).fetchone()
            if prior:
                return "duplicate" if (prior["owner_id"], prior["request_id"], prior["estimated_input_tokens"], prior["reserved_output_tokens"]) == (owner_id, request_id, estimated_input, reserved_output) else "conflict"
            request = db.execute("SELECT window_start,status FROM quota_requests WHERE owner_id=? AND request_id=?", (owner_id, request_id)).fetchone()
            if not request or request["status"] != "admitted":
                return "request_unavailable"
            window_start = request["window_start"]
            window = db.execute("SELECT tokens_consumed,tokens_reserved FROM quota_windows WHERE owner_id=? AND window_start=?", (owner_id, window_start)).fetchone()
            if window is None or window["tokens_consumed"] + window["tokens_reserved"] + amount > daily_limit:
                return "exceeded"
            db.execute("UPDATE quota_windows SET tokens_reserved=tokens_reserved+?,updated_at=? WHERE owner_id=? AND window_start=?", (amount, stamp, owner_id, window_start))
            db.execute("INSERT INTO quota_reservations(reservation_id,owner_id,request_id,window_start,estimated_input_tokens,reserved_output_tokens,reserved_tokens,status,created_at) VALUES(?,?,?,?,?,?,?,'reserved',?)",
                       (reservation_id, owner_id, request_id, window_start, estimated_input, reserved_output, amount, stamp))
        return "reserved"

    def reconcile_quota_tokens(self, reservation_id: str, actual_input: int | None, actual_output: int | None) -> int | None:
        stamp = now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            reservation = db.execute("SELECT * FROM quota_reservations WHERE reservation_id=?", (reservation_id,)).fetchone()
            if not reservation or reservation["status"] != "reserved":
                return None
            actual_known = actual_input is not None and actual_output is not None
            charged = max(0, actual_input) + max(0, actual_output) if actual_known else reservation["reserved_tokens"]
            db.execute("UPDATE quota_windows SET tokens_reserved=MAX(0,tokens_reserved-?),tokens_consumed=tokens_consumed+?,updated_at=? WHERE owner_id=? AND window_start=?",
                       (reservation["reserved_tokens"], charged, stamp, reservation["owner_id"], reservation["window_start"]))
            db.execute("UPDATE quota_reservations SET actual_input_tokens=?,actual_output_tokens=?,charged_tokens=?,status='reconciled',reconciled_at=? WHERE reservation_id=? AND status='reserved'",
                       (actual_input, actual_output, charged, stamp, reservation_id))
        return charged

    def finalize_quota_request(self, owner_id: str, request_id: str, status: str) -> bool:
        stamp = now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT status FROM quota_requests WHERE owner_id=? AND request_id=?", (owner_id, request_id)).fetchone()
            if not current:
                return False
            if current["status"] != "admitted":
                return current["status"] == status
            db.execute("UPDATE quota_requests SET status=?,updated_at=?,terminal_at=? WHERE owner_id=? AND request_id=? AND status='admitted'",
                       (status, stamp, stamp, owner_id, request_id))
        return True

    def quota_snapshot(self, owner_id: str, window_start: datetime) -> dict[str, int | str]:
        start = self._quota_stamp(window_start)
        with self.connect() as db:
            row = db.execute("SELECT requests_used,tokens_consumed,tokens_reserved FROM quota_windows WHERE owner_id=? AND window_start=?", (owner_id, start)).fetchone()
        return {"window": "utc_day", "requests_used": int(row["requests_used"]) if row else 0,
                "tokens_consumed": int(row["tokens_consumed"]) if row else 0,
                "tokens_reserved": int(row["tokens_reserved"]) if row else 0}

    def recover_quota_requests(self, stale_before: datetime) -> int:
        cutoff = self._quota_stamp(stale_before)
        stamp = now()
        recovered = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT q.owner_id,q.request_id,q.window_start,q.status FROM quota_requests q
              WHERE (q.status='admitted' AND q.updated_at < ?)
                 OR EXISTS (SELECT 1 FROM quota_reservations r WHERE r.owner_id=q.owner_id AND r.request_id=q.request_id AND r.status='reserved' AND q.status!='admitted')""", (cutoff,)).fetchall()
            for request in rows:
                reservations = db.execute("SELECT reservation_id,reserved_tokens FROM quota_reservations WHERE owner_id=? AND request_id=? AND status='reserved'",
                                          (request["owner_id"], request["request_id"])).fetchall()
                for reservation in reservations:
                    amount = int(reservation["reserved_tokens"])
                    db.execute("UPDATE quota_windows SET tokens_reserved=MAX(0,tokens_reserved-?),tokens_consumed=tokens_consumed+?,updated_at=? WHERE owner_id=? AND window_start=?",
                               (amount, amount, stamp, request["owner_id"], request["window_start"]))
                    db.execute("UPDATE quota_reservations SET charged_tokens=reserved_tokens,status='interrupted',reconciled_at=? WHERE reservation_id=? AND status='reserved'",
                               (stamp, reservation["reservation_id"]))
                if request["status"] == "admitted":
                    db.execute("UPDATE quota_requests SET status='interrupted',updated_at=?,terminal_at=? WHERE owner_id=? AND request_id=? AND status='admitted'",
                               (stamp, stamp, request["owner_id"], request["request_id"]))
                recovered += 1
        return recovered

    def ensure_owner(self, owner_id: str, label: str = "Account") -> None:
        """Create only an explicit authenticated owner; never adopt legacy profiles."""
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO local_profiles(id,label,created_at) VALUES(?,?,?)", (owner_id, label[:80], now()))

    def save(self, owner: str, assistant: str, payload: dict[str, Any], idempotency_key: str | None = None) -> dict[str, Any]:
        tree = payload["conversation"]
        conv_id = tree["id"]
        stamp = now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if idempotency_key:
                prior = db.execute("SELECT assistant,conversation_id FROM request_dedup WHERE owner_id=? AND request_key=?", (owner, idempotency_key)).fetchone()
                if prior:
                    existing = db.execute("SELECT * FROM conversations WHERE owner_id=? AND assistant=? AND id=?", (owner, prior["assistant"], prior["conversation_id"])).fetchone()
                    if existing:
                        return {"id": existing["id"], "assistant": existing["assistant"], "title": existing["title"], "updated_at": existing["updated_at"],
                                "conversation": json.loads(existing["state_json"]), "preferences": json.loads(existing["preferences_json"]),
                                "selected_document_ids": [], "draft": existing["draft"], "status": existing["status"]}
            old = db.execute("SELECT created_at FROM conversations WHERE owner_id=? AND assistant=? AND id=?", (owner, assistant, conv_id)).fetchone()
            created = old["created_at"] if old else stamp
            title = str(tree.get("title") or "New conversation")[:180]
            db.execute("""INSERT INTO conversations(owner_id,assistant,id,title,state_json,preferences_json,draft,status,created_at,updated_at)
              VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(owner_id,assistant,id) DO UPDATE SET title=excluded.title,state_json=excluded.state_json,
              preferences_json=excluded.preferences_json,draft=excluded.draft,status=excluded.status,updated_at=excluded.updated_at""",
              (owner, assistant, conv_id, title, json.dumps(tree, ensure_ascii=False), json.dumps(payload.get("preferences", {}), ensure_ascii=False),
               payload.get("draft", ""), payload.get("status", "completed"), created, stamp))
            db.execute("DELETE FROM messages WHERE owner_id=? AND assistant=? AND conversation_id=?", (owner, assistant, conv_id))
            db.execute("DELETE FROM document_selections WHERE owner_id=? AND assistant=? AND conversation_id=?", (owner, assistant, conv_id))
            db.execute("DELETE FROM conversation_preferences WHERE owner_id=? AND assistant=? AND conversation_id=?", (owner, assistant, conv_id))
            db.execute("DELETE FROM message_branches WHERE owner_id=? AND assistant=? AND conversation_id=?", (owner, assistant, conv_id))
            db.execute("DELETE FROM citations WHERE owner_id=? AND assistant=? AND conversation_id=?", (owner, assistant, conv_id))
            for node in tree.get("nodes", {}).values():
                db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)", (node["id"], owner, assistant, conv_id, node.get("parentId"), node["role"], node["content"], node.get("state"), node.get("createdAt", stamp), json.dumps(node, ensure_ascii=False)))
                if node.get("parentId") is not None:
                    db.execute("INSERT INTO message_branches(owner_id,assistant,conversation_id,parent_message_id,child_message_id,selected) VALUES(?,?,?,?,?,?)", (owner, assistant, conv_id, node.get("parentId"), node["id"], int(node.get("id") in (tree.get("nodes", {}).get(node.get("parentId"), {}).get("childIds", [])) and tree.get("nodes", {}).get(node.get("parentId"), {}).get("selectedChildId") == node.get("id"))))
                rag = node.get("rag")
                if isinstance(rag, dict):
                    db.execute("INSERT INTO citations(owner_id,assistant,conversation_id,message_id,citation_json) VALUES(?,?,?,?,?)", (owner, assistant, conv_id, node["id"], json.dumps(rag.get("citations", []), ensure_ascii=False)))
            db.executemany("INSERT INTO document_selections VALUES(?,?,?,?)", [(owner, assistant, conv_id, doc) for doc in payload.get("selected_document_ids", [])])
            db.execute("INSERT INTO conversation_preferences VALUES(?,?,?, ?,?)", (owner, assistant, conv_id, json.dumps(payload.get("preferences", {}), ensure_ascii=False), stamp))
            if idempotency_key:
                db.execute("INSERT OR IGNORE INTO request_dedup(owner_id,request_key,assistant,conversation_id,created_at) VALUES(?,?,?,?,?)", (owner, idempotency_key, assistant, conv_id, stamp))
        return {"id": conv_id, "assistant": assistant, "title": title, "updated_at": stamp, "conversation": tree,
                "preferences": payload.get("preferences", {}), "selected_document_ids": payload.get("selected_document_ids", []),
                "draft": payload.get("draft", ""), "status": payload.get("status", "completed")}

    def import_batch(self, owner: str, import_key: str, items: list[tuple[str, dict[str, Any]]]) -> tuple[int, bool]:
        """Atomically import only absent conversation IDs and record the import key."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            found = db.execute("SELECT conversation_count FROM import_records WHERE owner_id=? AND import_key=?", (owner, import_key)).fetchone()
            imported = 0
            for assistant, payload in items:
                tree = payload["conversation"]
                conv_id = tree["id"]
                if db.execute("SELECT 1 FROM conversations WHERE owner_id=? AND assistant=? AND id=?", (owner, assistant, conv_id)).fetchone():
                    continue
                stamp = now()
                title = str(tree.get("title") or "New conversation")[:180]
                db.execute("INSERT INTO conversations(owner_id,assistant,id,title,state_json,preferences_json,draft,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (owner, assistant, conv_id, title, json.dumps(tree, ensure_ascii=False), json.dumps(payload.get("preferences", {}), ensure_ascii=False),
                            payload.get("draft", ""), payload.get("status", "completed"), stamp, stamp))
                nodes = tree.get("nodes", {})
                for node in nodes.values():
                    db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)", (node["id"], owner, assistant, conv_id, node.get("parentId"), node["role"], node["content"], node.get("state"), node.get("createdAt", stamp), json.dumps(node, ensure_ascii=False)))
                    if node.get("parentId") is not None:
                        parent = nodes.get(node.get("parentId"), {})
                        selected = node["id"] in parent.get("childIds", []) and parent.get("selectedChildId") == node["id"]
                        db.execute("INSERT INTO message_branches(owner_id,assistant,conversation_id,parent_message_id,child_message_id,selected) VALUES(?,?,?,?,?,?)", (owner, assistant, conv_id, node.get("parentId"), node["id"], int(selected)))
                    rag = node.get("rag")
                    if isinstance(rag, dict):
                        db.execute("INSERT INTO citations(owner_id,assistant,conversation_id,message_id,citation_json) VALUES(?,?,?,?,?)", (owner, assistant, conv_id, node["id"], json.dumps(rag.get("citations", []), ensure_ascii=False)))
                db.executemany("INSERT INTO document_selections VALUES(?,?,?,?)", [(owner, assistant, conv_id, doc) for doc in payload.get("selected_document_ids", [])])
                db.execute("INSERT INTO conversation_preferences VALUES(?,?,?,?,?)", (owner, assistant, conv_id, json.dumps(payload.get("preferences", {}), ensure_ascii=False), stamp))
                imported += 1
            if not found:
                db.execute("INSERT INTO import_records(owner_id,import_key,imported_at,conversation_count) VALUES(?,?,datetime('now'),?)", (owner, import_key, imported))
            return int(found[0]) if found else imported, bool(found)

    def get(self, owner: str, assistant: str, conv_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM conversations WHERE owner_id=? AND assistant=? AND id=?", (owner, assistant, conv_id)).fetchone()
            if row is None: return None
            selected = [str(item[0]) for item in db.execute("SELECT document_id FROM document_selections WHERE owner_id=? AND assistant=? AND conversation_id=?", (owner, assistant, conv_id))]
            pref = db.execute("SELECT preferences_json FROM conversation_preferences WHERE owner_id=? AND assistant=? AND conversation_id=?", (owner, assistant, conv_id)).fetchone()
        return {"id": row["id"], "assistant": row["assistant"], "title": row["title"], "updated_at": row["updated_at"],
                "conversation": json.loads(row["state_json"]), "preferences": json.loads(pref[0]) if pref else json.loads(row["preferences_json"]),
                "selected_document_ids": selected, "draft": row["draft"], "status": row["status"]}

    def resolve_active_branch(
        self,
        owner: str,
        assistant: str,
        conv_id: str,
        active_branch_id: str,
        *,
        include_target_user: bool,
    ) -> tuple[list[dict[str, str]], list[str]] | None:
        """Load a bounded branch path from an owner-scoped persisted conversation.

        General Chat points at the current user node. Document Chat points at its
        pending assistant node; that node's user parent ends the history branch.
        """
        saved = self.get(owner, assistant, conv_id)
        if not saved:
            return None
        tree = saved["conversation"]
        nodes = tree.get("nodes") if isinstance(tree, dict) else None
        if not isinstance(nodes, dict):
            return None
        active = nodes.get(active_branch_id)
        if not isinstance(active, dict):
            return None
        target = active
        if assistant == "document" and active.get("role") == "assistant":
            parent_id = active.get("parentId")
            target = nodes.get(parent_id) if isinstance(parent_id, str) else None
        if not isinstance(target, dict) or target.get("role") != "user":
            return None
        target_id = target.get("id")
        if not isinstance(target_id, str):
            return None
        path: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor: dict[str, Any] | None = target
        while isinstance(cursor, dict):
            node_id = cursor.get("id")
            if not isinstance(node_id, str) or node_id in seen or cursor.get("conversationId") != conv_id:
                return None
            seen.add(node_id)
            path.append(cursor)
            parent_id = cursor.get("parentId")
            if parent_id is None:
                break
            cursor = nodes.get(parent_id)
            if not isinstance(cursor, dict):
                return None
        path.reverse()
        if not include_target_user:
            path = path[:-1]
        messages = [
            {"role": node["role"], "content": node["content"]}
            for node in path[-16:]
            if node.get("role") in {"user", "assistant"}
            and isinstance(node.get("content"), str)
            and node.get("state") not in {"error", "stopped"}
            and not (node.get("state") == "streaming" and not node.get("content"))
        ]
        # A stopped/failed empty response can leave its user message as a
        # dangling tail. Remove that incomplete turn before the next user prompt.
        while include_target_user and len(messages) > 1 and messages[-1]["role"] == messages[-2]["role"] == "user":
            messages.pop(-2)
        source_ids = target.get("sourceDocumentIds", [])
        if not isinstance(source_ids, list) or any(not isinstance(item, str) for item in source_ids):
            source_ids = []
        return messages, list(source_ids)

    def pending_response_belongs_to_branch(
        self,
        owner: str,
        assistant: str,
        conv_id: str,
        active_branch_id: str,
        response_message_id: str,
    ) -> bool:
        saved = self.get(owner, assistant, conv_id)
        if not saved:
            return False
        tree = saved["conversation"]
        nodes = tree.get("nodes", {})
        response = nodes.get(response_message_id) if isinstance(nodes, dict) else None
        active = nodes.get(active_branch_id) if isinstance(nodes, dict) else None
        if not isinstance(response, dict) or not isinstance(active, dict):
            return False
        if response.get("role") != "assistant" or response.get("state") != "streaming":
            return False
        expected_parent = active_branch_id
        if assistant == "document":
            if response_message_id != active_branch_id:
                return False
            expected_parent = response.get("parentId")
            parent = nodes.get(expected_parent) if isinstance(expected_parent, str) else None
            return bool(isinstance(parent, dict) and parent.get("role") == "user")
        return response.get("parentId") == expected_parent and active.get("role") == "user"

    def list(self, owner: str, assistant: str, query: str, offset: int, limit: int) -> tuple[list[dict[str, Any]], int]:
        where = "owner_id=? AND assistant=? AND (?='' OR title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM messages m WHERE m.owner_id=conversations.owner_id AND m.assistant=conversations.assistant AND m.conversation_id=conversations.id AND m.content LIKE ? ESCAPE '\\'))"
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self.connect() as db:
            total = int(db.execute(f"SELECT COUNT(*) FROM conversations WHERE {where}", (owner, assistant, query, f"%{escaped}%", f"%{escaped}%")).fetchone()[0])
            rows = db.execute(f"SELECT id,title,updated_at,status,state_json FROM conversations WHERE {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?", (owner, assistant, query, f"%{escaped}%", f"%{escaped}%", limit, offset)).fetchall()
        return ([{"id": r["id"], "title": r["title"], "updated_at": r["updated_at"], "status": r["status"], "conversation": json.loads(r["state_json"])} for r in rows], total)

    def delete(self, owner: str, assistant: str, conv_id: str) -> bool:
        with self.connect() as db:
            cur = db.execute("DELETE FROM conversations WHERE owner_id=? AND assistant=? AND id=?", (owner, assistant, conv_id))
            return cur.rowcount > 0

    def record_usage(self, owner: str, assistant: str, conv_id: str, request_id: str, metrics: dict[str, Any]) -> None:
        with self.connect() as db:
            exists = db.execute("SELECT 1 FROM conversations WHERE owner_id=? AND assistant=? AND id=?", (owner, assistant, conv_id)).fetchone()
            if not exists:
                raise KeyError("conversation_not_found")
            db.execute("INSERT OR IGNORE INTO usage_records(id,owner_id,assistant,conversation_id,request_id,metrics_json,created_at) VALUES(?,?,?,?,?,?,?)",
                       (str(uuid.uuid4()), owner, assistant, conv_id, request_id, json.dumps(metrics, ensure_ascii=False), now()))

    def finalize_execution(
        self,
        *,
        owner: str,
        assistant: str,
        conversation_id: str,
        response_message_id: str,
        content: str,
        message_metrics: dict[str, Any] | None,
        rag_result: dict[str, Any] | None,
        request_id: str,
        model: str,
        strategy: str,
        usage: dict[str, Any],
    ) -> bool:
        """Atomically persist a response and its owner-scoped usage record."""
        stamp = now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state_json FROM conversations WHERE owner_id=? AND assistant=? AND id=?",
                (owner, assistant, conversation_id),
            ).fetchone()
            if row is None:
                return False
            tree = json.loads(row["state_json"])
            nodes = tree.get("nodes", {})
            node = nodes.get(response_message_id) if isinstance(nodes, dict) else None
            if not isinstance(node, dict) or node.get("role") != "assistant" or node.get("conversationId") != conversation_id:
                return False
            node["content"] = content
            node["state"] = None
            if assistant == "document" and rag_result is not None:
                rag_result = {**rag_result, "request_id": request_id}
                node["rag"] = rag_result
            elif message_metrics is not None:
                node["metrics"] = message_metrics
            payload = json.dumps(node, ensure_ascii=False)
            db.execute(
                "UPDATE messages SET content=?,state=NULL,payload_json=? WHERE owner_id=? AND assistant=? AND conversation_id=? AND id=?",
                (content, payload, owner, assistant, conversation_id, response_message_id),
            )
            db.execute(
                "UPDATE conversations SET state_json=?,status='completed',updated_at=? WHERE owner_id=? AND assistant=? AND id=?",
                (json.dumps(tree, ensure_ascii=False), stamp, owner, assistant, conversation_id),
            )
            if assistant == "document" and rag_result is not None:
                db.execute("DELETE FROM citations WHERE owner_id=? AND assistant=? AND conversation_id=? AND message_id=?",
                           (owner, assistant, conversation_id, response_message_id))
                db.execute("INSERT INTO citations(owner_id,assistant,conversation_id,message_id,citation_json) VALUES(?,?,?,?,?)",
                           (owner, assistant, conversation_id, response_message_id, json.dumps(rag_result.get("citations", []), ensure_ascii=False)))
            metrics = {
                **usage,
                "model": model,
                "strategy": strategy,
                "assistant_domain": assistant,
                "completion_status": "completed",
            }
            db.execute(
                "INSERT OR IGNORE INTO usage_records(id,owner_id,assistant,conversation_id,request_id,metrics_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), owner, assistant, conversation_id, request_id, json.dumps(metrics, ensure_ascii=False), stamp),
            )
        return True
