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


# 构造身份验证失败的错误。
def unauthorized():
    return GatewayError(401, "invalid_api_key", "A valid PrivacyGate token is required.")


# 构造权限不足的错误。
def forbidden():
    return GatewayError(403, "forbidden", "This account cannot access that resource.")


# 根据密码和盐值计算密码摘要。
def password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


# 校验账号凭据输入并返回规范化结果。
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
    # 初始化账号存储和本地凭据管理。
    def __init__(self, profiles):
        self.profiles = profiles
        self.path = profiles.root / "accounts.sqlite3"
        self._registration = Lock()
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        with self.connect() as db:
            db.executescript(ACCOUNT_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(accounts)")}
            for column in ("is_admin", "disabled", "initial_password"):
                if column not in columns:
                    db.execute(f"ALTER TABLE accounts ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
            if not db.execute("SELECT 1 FROM accounts WHERE username='admin'").fetchone():
                profile = profiles.create({"name": "admin"})
                salt = secrets.token_bytes(16)
                db.execute("""INSERT INTO accounts
                              (username, profile_id, salt, password_hash, is_admin, initial_password)
                              VALUES ('admin', ?, ?, ?, 1, 1)""", (profile.id, salt, password_hash("admin", salt)))
        self.vault = AESGCM(self._vault_key(profiles.root / "upstream-vault.key"))

    # 获取本地凭证加密密钥。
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

    # 建立账号数据库连接。
    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    # 注册本地账号并初始化对应配置。
    def register(self, body):
        username, password = credentials(body, registering=True)
        salt = secrets.token_bytes(16)
        digest = password_hash(password, salt)
        with self._registration, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM accounts WHERE username = ?", (username,)).fetchone():
                raise GatewayError(409, "username_taken", "That username is already registered.")
            profile = self.profiles.create({"name": body["username"]})
            db.execute("INSERT INTO accounts (username, profile_id, salt, password_hash) VALUES (?, ?, ?, ?)",
                       (username, profile.id, salt, digest))
        return {"username": username, "profile_id": profile.id}

    # 验证登录凭据并签发访问令牌。
    def login(self, body):
        new_password = None
        if isinstance(body, dict) and "new_password" in body:
            body = body.copy()
            new_password = body.pop("new_password")
        username, password = credentials(body)
        with self.connect() as db:
            row = db.execute("SELECT * FROM accounts WHERE username = ?", (username,)).fetchone()
        expected = row["password_hash"] if row else bytes(32)
        actual = password_hash(password, row["salt"] if row else bytes(16))
        if not hmac.compare_digest(expected, actual) or row is None or row["disabled"]:
            raise GatewayError(401, "invalid_login", "Incorrect username or password.")
        if row["initial_password"]:
            if new_password is None:
                raise GatewayError(403, "initial_password", "Set a new password before signing in.")
            credentials({"username": username, "password": new_password}, registering=True)
            salt = secrets.token_bytes(16)
            with self.connect() as db:
                updated = password_hash(new_password, salt)
                changed = db.execute("""UPDATE accounts SET salt=?, password_hash=?, initial_password=0
                                        WHERE username=? AND initial_password=1 AND password_hash=?""",
                                     (salt, updated, username, expected))
                expected = updated
                if not changed.rowcount:
                    raise unauthorized()
        elif new_password is not None:
            raise invalid("Initial password already changed.")
        return {**self.issue(username, "management", "CLI login", verified_hash=expected), "profile_id": row["profile_id"],
                "username": username, "is_admin": bool(row["is_admin"])}

    # 校验旧密码并更新账号密码。
    def change_password(self, identity, body):
        if not isinstance(body, dict) or body.keys() != {"current_password", "new_password"}:
            raise invalid("请提供当前密码和新密码。")
        username = identity["username"]
        old, new = body["current_password"], body["new_password"]
        if not isinstance(old, str) or not 1 <= len(old) <= 256:
            raise invalid("请输入当前密码。")
        if not isinstance(new, str) or not 8 <= len(new) <= 256 or new == old:
            raise invalid("新密码须为 8 至 256 个字符，且不能与当前密码相同。")
        with self.connect() as db:
            row = db.execute("SELECT salt, password_hash FROM accounts WHERE username=?", (username,)).fetchone()
            if not row or not hmac.compare_digest(row["password_hash"], password_hash(old, row["salt"])):
                raise GatewayError(403, "wrong_password", "当前密码不正确。")
            salt = secrets.token_bytes(16)
            digest = password_hash(new, salt)
            changed = db.execute("""UPDATE accounts SET salt=?, password_hash=?
                                    WHERE username=? AND disabled=0 AND password_hash=?""",
                                 (salt, digest, username, row["password_hash"]))
            if not changed.rowcount:
                raise unauthorized()
            db.execute("DELETE FROM tokens WHERE username=? AND scope='management' AND id<>?",
                       (username, identity["id"]))
        return {"ok": True}

    # 签发指定用途的访问令牌。
    def issue(self, username, scope, label, *, verified_hash=None):
        prefix = "pgm" if scope == "management" else "pgh"
        token = f"{prefix}_{secrets.token_urlsafe(32)}"
        key, now = uuid4().hex, int(time())
        expiry = now + 12 * 3600 if scope == "management" else None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("SELECT password_hash FROM accounts WHERE username=? AND disabled=0 AND initial_password=0",
                                (username,)).fetchone()
            # 验证密码后账号状态可能已变，签发令牌前在事务内再次核对。
            if not active or (verified_hash is not None and active["password_hash"] != verified_hash):
                raise unauthorized()
            if expiry is not None:
                db.execute("DELETE FROM tokens WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO tokens VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (key, self.digest(token), username, scope, label, now, expiry))
        return {"id": key, "token": token, "label": label, "expires_at": expiry}

    # 计算访问令牌摘要，用于数据库查询。
    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode("utf-8")).digest()

    # 校验令牌及访问范围，返回对应账号信息。
    def check(self, header, scope):
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 128:
            raise unauthorized()
        with self.connect() as db:
            row = db.execute("""
                SELECT tokens.id, tokens.scope, tokens.username, accounts.profile_id, accounts.is_admin
                FROM tokens JOIN accounts USING (username)
                WHERE accounts.disabled=0 AND digest = ? AND (expires_at IS NULL OR expires_at > ?)
            """, (self.digest(token), int(time()))).fetchone()
        if row is None or row["scope"] != scope:
            raise unauthorized()
        return dict(row)

    # 修改账号管理员权限。
    def grant_admin(self, username):
        # Local maintenance command only. No HTTP role assignment.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = username.casefold()
            changed = db.execute("UPDATE accounts SET is_admin=1 WHERE username=? AND disabled=0", (key,))
            if not changed.rowcount:
                raise invalid("No active account with that username.")
            db.execute("DELETE FROM tokens WHERE username=? AND scope='management'", (key,))

    # 查询账号管理所需的成员信息。
    def members(self, identity):
        if not identity["is_admin"]:
            raise forbidden()
        with self.connect() as db:
            rows = db.execute("""
                SELECT username, is_admin, disabled, count(tokens.id) AS harness_tokens
                FROM accounts LEFT JOIN (SELECT id, username FROM tokens WHERE scope='harness') AS tokens USING (username)
                GROUP BY username ORDER BY is_admin DESC, username
            """)
            return [dict(row) for row in rows]

    # 执行管理员允许的账号管理操作。
    def manage(self, identity, body):
        if not identity["is_admin"]:
            raise forbidden()
        if (not isinstance(body, dict) or body.keys() != {"username", "action"}
                or not isinstance(body["username"], str) or body["action"] not in ("disable", "enable", "revoke")):
            raise invalid("Select an account and a supported action.")
        name, action = body["username"], body["action"]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            member = db.execute("SELECT is_admin FROM accounts WHERE username=?", (name,)).fetchone()
            if not member or member["is_admin"]:
                raise forbidden()
            if action == "revoke":
                db.execute("DELETE FROM tokens WHERE username=? AND scope='harness'", (name,))
            else:
                db.execute("UPDATE accounts SET disabled=? WHERE username=?", (action == "disable", name))
                if action == "disable":
                    db.execute("DELETE FROM tokens WHERE username=?", (name,))
        return {"ok": True}

    # 查询指定账号的令牌摘要信息。
    def list_tokens(self, username):
        with self.connect() as db:
            rows = db.execute("""
                SELECT id, label, created_at FROM tokens
                WHERE username = ? AND scope = 'harness' ORDER BY created_at DESC
            """, (username,)).fetchall()
        return [dict(row) for row in rows]

    # 撤销指定接入令牌。
    def revoke(self, username, key, scope):
        with self.connect() as db:
            row = db.execute("DELETE FROM tokens WHERE id = ? AND username = ? AND scope = ?",
                             (key, username, scope))
        if row.rowcount != 1:
            raise GatewayError(404, "token_not_found", "No such token in this account.")

    # 加密保存账号的上游模型密钥。
    def save_upstream_key(self, profile_id, endpoint, value):
        if not isinstance(value, str) or not 1 <= len(value) <= 4096 or any(
            ord(char) < 33 or ord(char) > 126 for char in value
        ):
            raise invalid("Invalid upstream API key.")
        key = uuid4().hex
        nonce = os.urandom(12)
        # 将密钥绑定到账号、凭据编号和服务地址，避免换地址后误用旧密钥。
        associated = f"{profile_id}\n{key}\n{endpoint}".encode()
        encrypted = self.vault.encrypt(nonce, value.encode(), associated)
        self.profiles.db(profile_id).put_upstream_key(key, nonce + encrypted)
        return key

    # 读取并解密当前路由使用的上游密钥。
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
