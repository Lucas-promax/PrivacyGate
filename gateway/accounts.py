"""Local accounts, scoped access tokens, and upstream credential encryption."""

from contextlib import closing, contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Lock
from time import time
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import GatewayError, invalid

ACCOUNT_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    username TEXT PRIMARY KEY, profile_id TEXT NOT NULL UNIQUE, salt BLOB NOT NULL, password_hash BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    id TEXT PRIMARY KEY, digest BLOB NOT NULL UNIQUE, username TEXT NOT NULL REFERENCES accounts(username),
    scope TEXT NOT NULL, label TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER
);
CREATE INDEX IF NOT EXISTS tokens_by_account ON tokens(username, scope);
"""


def unauthorized():
    return GatewayError(401, "invalid_api_key", "A valid PrivacyGate token is required.")


def forbidden():
    return GatewayError(403, "forbidden", "This account cannot access that resource.")


def password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def credentials(body, *, registering=False):
    if not isinstance(body, dict) or body.keys() != {"username", "password"}:
        raise invalid("Supply username and password.")
    username, password = body["username"], body["password"]
    if (not isinstance(username, str) or not 1 <= len(username) <= 48
            or not all(char.isalnum() or char in "-_." for char in username)):
        raise invalid("Use 1–48 letters, numbers, dots, hyphens, or underscores for the username.")
    if not isinstance(password, str) or not 1 <= len(password) <= 256 or (registering and len(password) < 8):
        raise invalid("Use an account password of 8–256 characters.")
    return username.casefold(), password


class Accounts:
    def __init__(self, profiles):
        self.profiles = profiles
        self.path = profiles.root / "accounts.sqlite3"
        self._registration = Lock()
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        with self.connect() as db:
            db.executescript(ACCOUNT_SCHEMA)
        self.vault = AESGCM(self._vault_key(profiles.root / "upstream-vault.key"))

    @staticmethod
    def _vault_key(path: Path):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as file:
                file.write(AESGCM.generate_key(bit_length=256))
                file.flush()
                os.fsync(file.fileno())
        if path.is_symlink():
            raise OSError("Invalid local vault key.")
        return path.read_bytes()

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def register(self, body):
        username, password = credentials(body, registering=True)
        salt = secrets.token_bytes(16)
        digest = password_hash(password, salt)
        with self._registration, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM accounts WHERE username = ?", (username,)).fetchone():
                raise GatewayError(409, "username_taken", "That username is already registered.")
            profile = self.profiles.create({"name": body["username"]})
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?)", (username, profile.id, salt, digest))
        return {"username": username, "profile_id": profile.id}

    def login(self, body):
        username, password = credentials(body)
        with self.connect() as db:
            row = db.execute("SELECT * FROM accounts WHERE username = ?", (username,)).fetchone()
        expected = row["password_hash"] if row else bytes(32)
        actual = password_hash(password, row["salt"] if row else bytes(16))
        if not hmac.compare_digest(expected, actual) or row is None:
            raise GatewayError(401, "invalid_login", "Incorrect username or password.")
        return {**self.issue(username, "management", "CLI login"), "profile_id": row["profile_id"], "username": username}

    def issue(self, username, scope, label):
        prefix = "pgm" if scope == "management" else "pgh"
        token = f"{prefix}_{secrets.token_urlsafe(32)}"
        key, now = uuid4().hex, int(time())
        expiry = now + 12 * 3600 if scope == "management" else None
        with self.connect() as db:
            if expiry is not None:
                db.execute("DELETE FROM tokens WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO tokens VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (key, self.digest(token), username, scope, label, now, expiry))
        return {"id": key, "token": token, "label": label, "expires_at": expiry}

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode("utf-8")).digest()

    def check(self, header, scope):
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 128:
            raise unauthorized()
        with self.connect() as db:
            row = db.execute("""
                SELECT tokens.id, tokens.scope, tokens.username, accounts.profile_id
                FROM tokens JOIN accounts USING (username)
                WHERE digest = ? AND (expires_at IS NULL OR expires_at > ?)
            """, (self.digest(token), int(time()))).fetchone()
        if row is None or row["scope"] != scope:
            raise unauthorized()
        return dict(row)

    def list_tokens(self, username):
        with self.connect() as db:
            rows = db.execute("""
                SELECT id, label, created_at FROM tokens
                WHERE username = ? AND scope = 'harness' ORDER BY created_at DESC
            """, (username,)).fetchall()
        return [dict(row) for row in rows]

    def revoke(self, username, key, scope):
        with self.connect() as db:
            row = db.execute("DELETE FROM tokens WHERE id = ? AND username = ? AND scope = ?",
                             (key, username, scope))
        if row.rowcount != 1:
            raise GatewayError(404, "token_not_found", "No such token in this account.")

    def save_upstream_key(self, profile_id, endpoint, value):
        if not isinstance(value, str) or not 1 <= len(value) <= 4096 or any(
            ord(char) < 33 or ord(char) > 126 for char in value
        ):
            raise invalid("Invalid upstream API key.")
        key = uuid4().hex
        nonce = os.urandom(12)
        associated = f"{profile_id}\n{key}\n{endpoint}".encode()
        encrypted = self.vault.encrypt(nonce, value.encode(), associated)
        self.profiles.db(profile_id).put_upstream_key(key, nonce + encrypted)
        return key

    def upstream_key(self, profile_id, route):
        if route.credential_id is None:
            return None
        key = route.credential_id
        data = self.profiles.db(profile_id).upstream_key(key)
        if data is not None:
            associated = f"{profile_id}\n{key}\n{route.base_url}".encode()
            try:
                return self.vault.decrypt(data[:12], data[12:], associated).decode()
            except (InvalidTag, ValueError, UnicodeError):
                pass
        raise GatewayError(503, "upstream_key_unavailable", "The configured upstream credential cannot be loaded.")
