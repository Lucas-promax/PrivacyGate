"""Versioned account transfers. Only authenticated local snapshots may restore private rows."""
from base64 import b64decode, b64encode
from dataclasses import asdict
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from cryptography.exceptions import InvalidTag

from ..errors import GatewayError, invalid
from ..profiles import EDITABLE, Profile, atomic_json

LIMIT = 32 * 1024 * 1024
PORTABLE = {"routes", "active_route", "semantic_library", "gate3_failure", "workspace",
            "audit_retention_days", "mapping_ttl_seconds"}
TABLES = {
    "audit_events": "request_id,created_at,model,action,hits,elapsed_ms,config_version",
    "sessions": "id,model,route_version,created_at,active_at",
    "mappings": "session_id,placeholder,encrypted_value,expires_at,entity_type",
    "upstream_keys": "id,encrypted_value",
}


# 将数据序列化为 UTF-8 JSON 字节串。
def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


# 读取用于导出的审计与会话摘要。
def history(db):
    # Read-only reporting. Imported JSON is never treated as an authoritative audit log.
    result = {"audit": [], "sessions": []}
    for row in db.execute("SELECT * FROM audit_events ORDER BY created_at DESC"):
        result["audit"].append({**dict(row), "hits": json.loads(row["hits"])})
    for row in db.execute("SELECT id, model, created_at, active_at FROM sessions ORDER BY active_at DESC"):
        result["sessions"].append(dict(row))
    return result


# 收集账号私有数据库中的指定表数据。
def snapshot(db, profile):
    tables = {}
    used = {r.credential_id for r in profile.routes.values() if r.credential_id}
    for table, columns in TABLES.items():
        rows = tables[table] = []
        for row in db.execute(f"SELECT {columns} FROM {table}"):
            if table == "upstream_keys" and row["id"] not in used:
                continue
            if table == "mappings" and row["expires_at"] <= time():
                continue
            rows.append([b64encode(v).decode() if isinstance(v, bytes) else v for v in row])
    if used != {row[0] for row in tables["upstream_keys"]}:
        raise invalid("路由密钥缺失，请先重新设置该路由的密钥。")
    return tables


# 将已验证的快照数据写入目标数据库。
def merge_snapshot(db, tables):
    # SQL identifiers come exclusively from the local schema. Never execute imported SQL.
    for name, columns in TABLES.items():
        fields = columns.split(",")
        values = ",".join("?" for _ in fields)
        rows = tables[name]
        if "encrypted_value" in fields:
            i = fields.index("encrypted_value")
            for row in rows:
                row[i] = b64decode(row[i], validate=True)
        db.executemany(f"INSERT OR IGNORE INTO {name} ({columns}) VALUES ({values})", rows)
    db.execute("DELETE FROM mappings WHERE expires_at <= ?", (int(time()),))


class Persistence:
    # 绑定账号配置存储和本地备份加密器。
    def __init__(self, accounts):
        self.store = accounts.profiles
        self.vault = accounts.vault

    # 根据导出模式生成账号配置或本地快照数据。
    def export(self, key, *, backup=False):
        with self.store._lock:
            profile = self.store.get(key, active=True)
            source = asdict(profile)
            fields = EDITABLE - {"enabled"} if backup else PORTABLE
            settings = {field: source[field] for field in fields}
            data = {"format": "privacygate-export-v1", "settings": settings, "avatar": self.store.avatar(key)}
            if backup:
                with self.store.db(key).connect() as db:
                    db.execute("BEGIN")
                    data["tables"] = snapshot(db, profile)
                nonce = os.urandom(12)
                sealed = self.vault.encrypt(nonce, encode(data), f"backup-v1:{key}".encode())
                data = {"format": "privacygate-backup-v1", "payload": b64encode(nonce + sealed).decode()}
            else:
                with self.store.db(key).connect() as db:
                    db.execute("BEGIN")
                    data["history"] = history(db)
                for route in settings["routes"].values():
                    route.pop("api_key_env", None)
                    route.pop("credential_id", None)
            if len(encode(data)) > LIMIT - 1024:
                raise invalid("文件超过 32 MiB，请缩短审计保留期或使用 SQLite 快照。")
            return data

    # 解析并验证待恢复的导入数据。
    def _decode(self, key, data, before):
        if not isinstance(data, dict):
            raise ValueError
        backup = data.get("format") == "privacygate-backup-v1"
        if backup:
            if data.keys() != {"format", "payload"}:
                raise ValueError
            raw = b64decode(data["payload"], validate=True)
            data = json.loads(self.vault.decrypt(raw[:12], raw[12:], f"backup-v1:{key}".encode()))
        expected = {"format", "settings", "avatar"}
        if backup:
            expected.add("tables")
        elif "history" in data:
            expected.add("history")
        if data.keys() != expected or data["format"] != "privacygate-export-v1":
            raise ValueError
        fields = EDITABLE - {"enabled"} if backup else PORTABLE
        changes = data["settings"]
        if backup:
            changes.setdefault("detector_models", {})
        if changes.keys() != fields:
            raise ValueError
        if not backup:
            for alias, route in changes["routes"].items():
                if "credential_id" in route or "api_key_env" in route:
                    raise ValueError
                old = before.routes.get(alias)
                # 普通导入仅在别名和服务地址都相同时沿用本地密钥。
                if old and old.base_url == route.get("base_url"):
                    route["credential_id"] = old.credential_id
        source = asdict(before)
        config = {field: source[field] for field in EDITABLE}
        config.update(changes)
        if not backup:
            config["detector_models"] = {}
        after = Profile.parse(key, before.config_version + 1, config)
        avatar = self.store.validate_avatar(data["avatar"])
        return after, avatar, data.get("tables")

    # 核对配置版本，验证导入内容后更新账号配置和头像。
    # 本机备份还可合并私有数据，任一步骤失败时回滚数据库并恢复原文件。
    def restore(self, key, body):
        if (not isinstance(body, dict) or body.keys() != {"config_version", "data"}
                or type(body["config_version"]) is not int):
            raise invalid("请提供当前配置版本和导入文件。")
        with self.store._lock:
            before = self.store.get(key, active=True)
            if before.config_version != body["config_version"]:
                raise GatewayError(409, "profile_changed", "配置已改变，请刷新后重试。")
            try:
                after, avatar, tables = self._decode(key, body["data"], before)
            except (InvalidTag, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError, GatewayError):
                raise invalid("文件格式无效、版本不支持，或备份不属于当前账号和本机密钥。") from None
            folder = self.store._directory(key)
            settings_path, avatar_path = folder / "settings.json", folder / "avatar.json"
            previous = {route.credential_id for route in before.routes.values() if route.credential_id}
            retained = {route.credential_id for route in after.routes.values() if route.credential_id}
            # Keep rollback copies on the same filesystem, including on commit failure.
            with TemporaryDirectory(dir=folder, prefix=".restore-") as tmp:
                saved = Path(tmp)
                changed = []
                for path in (settings_path, avatar_path):
                    if path.is_symlink():
                        raise invalid("配置路径不能是符号链接。")
                    if path.exists():
                        os.link(path, saved / path.name)
                try:
                    with self.store.db(key).connect() as db:
                        db.execute("BEGIN IMMEDIATE")
                        if tables is not None:
                            merge_snapshot(db, tables)
                        db.executemany("DELETE FROM upstream_keys WHERE id=?", ((k,) for k in previous - retained))
                        for path, content in ((avatar_path, avatar), (settings_path, asdict(after))):
                            atomic_json(path, content)
                            changed.append(path)
                except Exception:
                    # 数据库事务自动回滚，已替换的配置文件按相反顺序恢复。
                    for path in reversed(changed):
                        old = saved / path.name
                        if old.exists():
                            old.replace(path)
                        else:
                            path.unlink(missing_ok=True)
                    raise
            return {"config_version": after.config_version, "routes": len(after.routes),
                    "rules": len(after.semantic_library.rules), "backup": tables is not None}
