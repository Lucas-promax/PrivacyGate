"""SQLite sessions, mappings and audit events for one profile."""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
from time import time
from uuid import uuid4

from ..errors import GatewayError

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_events (
    request_id TEXT PRIMARY KEY, created_at INTEGER NOT NULL, model TEXT,
    action TEXT NOT NULL, hits TEXT NOT NULL, elapsed_ms INTEGER NOT NULL,
    config_version INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_by_time ON audit_events(created_at);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, model TEXT NOT NULL, route_version TEXT NOT NULL,
    created_at INTEGER NOT NULL, active_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS mappings (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    placeholder TEXT NOT NULL, encrypted_value BLOB NOT NULL, expires_at INTEGER NOT NULL, entity_type TEXT NOT NULL,
    PRIMARY KEY (session_id, placeholder)
);
CREATE INDEX IF NOT EXISTS mappings_by_expiry ON mappings(expires_at);
CREATE TABLE IF NOT EXISTS upstream_keys (id TEXT PRIMARY KEY, encrypted_value BLOB NOT NULL);
"""


class ProfileDB:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        if self.path.is_symlink():
            raise OSError("Profile database must be a regular file")
        # The same private directory also contains the SQLite journal files.
        flags = os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.path, flags, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def initialize(self):
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version = 3;\nCOMMIT;")
            elif version == 1:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE mappings ADD COLUMN entity_type TEXT NOT NULL DEFAULT 'pii';
                    CREATE TABLE IF NOT EXISTS upstream_keys (id TEXT PRIMARY KEY, encrypted_value BLOB NOT NULL);
                    PRAGMA user_version = 3;
                    COMMIT;
                """)
            elif version == 2:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS upstream_keys (id TEXT PRIMARY KEY, encrypted_value BLOB NOT NULL);
                    PRAGMA user_version = 3;
                    COMMIT;
                """)
            elif version != 3:
                raise ValueError("Unsupported profile database version")

            db.executescript("""
                CREATE TABLE IF NOT EXISTS history_options (id INTEGER PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS history (kind TEXT, id TEXT, at REAL, summary TEXT, payload BLOB,
                                                    PRIMARY KEY(kind,id));
                CREATE INDEX IF NOT EXISTS history_time ON history(at);
            """)

    def put_upstream_key(self, key, ciphertext):
        with self.connect() as db:
            db.execute("INSERT INTO upstream_keys VALUES (?, ?)", (key, ciphertext))

    def upstream_key(self, key):
        with self.connect() as db:
            row = db.execute("SELECT encrypted_value FROM upstream_keys WHERE id = ?", (key,)).fetchone()
        return row[0] if row else None

    def delete_upstream_key(self, key):
        with self.connect() as db:
            db.execute("DELETE FROM upstream_keys WHERE id = ?", (key,))

    def add_event(self, event: dict, retention_days: int | None):
        with self.connect() as db:
            db.execute(
                """INSERT INTO audit_events VALUES
                   (:request_id, :created_at, :model, :action, :hits, :elapsed_ms, :config_version)""",
                {**event, "hits": json.dumps(event["hits"])},
            )
            if retention_days is not None:
                db.execute("DELETE FROM audit_events WHERE created_at < ?",
                           (event["created_at"] - retention_days * 86400,))

    def events(self, *, limit=50, offset=0, model=None, action=None, since=None):
        filters = (("model = ?", model), ("action = ?", action), ("created_at >= ?", since))
        clauses = [clause for clause, value in filters if value is not None]
        params = [value for _, value in filters if value is not None]
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as db:
            rows = db.execute(
                f"SELECT * FROM audit_events {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [{**dict(row), "hits": json.loads(row["hits"])} for row in rows]

    def event(self, request_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM audit_events WHERE request_id = ?", (request_id,)).fetchone()
        if row is None:
            raise GatewayError(404, "request_not_found", "No such request in this profile.")
        return {**dict(row), "hits": json.loads(row["hits"])}

    def create_session(self, model: str, route_version: str):
        key, now = uuid4().hex, int(time())
        with self.connect() as db:
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)", (key, model, route_version, now, now))
        return {"id": key, "model": model, "created_at": now, "active_at": now}

    def sessions(self, limit: int, offset: int):
        with self.connect() as db:
            rows = db.execute(
                "SELECT id, model, created_at, active_at FROM sessions ORDER BY active_at DESC, id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [dict(row) for row in rows]

    def check_session(self, key: str):
        with self.connect() as db:
            row = db.execute("SELECT id FROM sessions WHERE id = ?", (key,)).fetchone()
        if row is None:
            raise GatewayError(404, "session_not_found", "No such session in this profile.")

    def use_session(self, key: str, model: str, route_version: str):
        now = int(time())
        with self.connect() as db:
            changed = db.execute(
                "UPDATE sessions SET active_at = ? WHERE id = ? AND model = ? AND route_version = ?",
                (now, key, model, route_version),
            )
            if changed.rowcount != 1:
                raise GatewayError(404, "session_not_found", "No such session for this profile and model route.")
            db.execute("DELETE FROM mappings WHERE expires_at <= ?", (now,))

    def mappings(self, key: str):
        with self.connect() as db:
            return db.execute(
                """SELECT placeholder, encrypted_value, expires_at, entity_type
                   FROM mappings WHERE session_id = ? AND expires_at > ?""",
                (key, int(time())),
            ).fetchall()

    def mapping_summaries(self, key: str, limit: int, offset: int):
        with self.connect() as db:
            rows = db.execute("""
                SELECT placeholder, entity_type, expires_at FROM mappings
                WHERE session_id = ? AND expires_at > ?
                ORDER BY placeholder LIMIT ? OFFSET ?
            """, (key, int(time()), limit, offset)).fetchall()
        return [dict(row) for row in rows]

    def update_mappings(self, key: str, *, removed, added):
        with self.connect() as db:
            db.executemany("DELETE FROM mappings WHERE session_id = ? AND placeholder = ?",
                           ((key, token) for token in removed))
            db.executemany(
                """INSERT INTO mappings(session_id, placeholder, encrypted_value, expires_at, entity_type)
                   VALUES (?, ?, ?, ?, ?)""",
                ((key, *entry) for entry in added),
            )

    def backup(self, target: Path):
        with self.connect() as source, closing(sqlite3.connect(target)) as destination:
            source.execute("DELETE FROM mappings WHERE expires_at <= ?", (int(time()),))
            source.commit()
            source.backup(destination)
