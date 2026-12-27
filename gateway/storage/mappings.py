"""Session-scoped restore maps, with optional authenticated encryption at rest."""

import base64
import binascii
from dataclasses import dataclass
import json
import os
from threading import Lock
from time import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


# 从账号配置指定的环境变量读取密钥，构造 AES-GCM 加密器。
def cipher_for(profile):
    if profile.mapping_mode != "persistent":
        return None
    encoded = os.environ.get(profile.mapping_key_env, "")
    try:
        key = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        return None
    return AESGCM(key) if len(key) == 32 else None


class SessionMappings:
    # 初始化按账号和会话隔离的内存映射。
    def __init__(self):
        self._lock = Lock()
        self._memory = {}

    # 返回账号实际可用的映射保存模式。
    @staticmethod
    def mode(profile):
        if profile.mapping_mode == "persistent" and cipher_for(profile) is None:
            return "request"
        return profile.mapping_mode

    # 按账号配置选择请求级、内存会话或持久化映射。
    # 缺少会话 ID、密钥无效或解密失败时退回请求级，返回实际模式和可用快照。
    def open(self, profile, db, session_id):
        if session_id is None or profile.mapping_mode == "request":
            return "request", None
        if profile.mapping_mode == "session":
            entries = self._memory_in_scope((profile.id, session_id))
            return "session", MappingSnapshot(self, profile, db, session_id, entries)

        cipher = cipher_for(profile)
        if cipher is None:
            return "request", None
        entries = {}
        try:
            for row in db.mappings(session_id):
                token, value, expires, entity_type = row
                scope_data = associated_data(profile.id, session_id, token, expires)
                original = cipher.decrypt(value[:12], value[12:], scope_data).decode("utf-8")
                entries[token] = MappingEntry(original, entity_type, expires)
        # 任一条映射校验失败就放弃整份快照，避免只还原部分历史内容。
        except (InvalidTag, UnicodeError, ValueError):
            return "request", None
        return "persistent", MappingSnapshot(self, profile, db, session_id, entries, cipher)

    # 分页查询映射摘要，供调试界面展示。
    def summaries(self, profile, db, session_id, limit, offset):
        if profile.mapping_mode == "persistent":
            return db.mapping_summaries(session_id, limit, offset)
        if profile.mapping_mode == "session":
            entries = self._memory_in_scope((profile.id, session_id))
            return [
                {"placeholder": token, "entity_type": entry.entity_type, "expires_at": entry.expires_at}
                for token, entry in sorted(entries.items())[offset:offset + limit]
            ]
        return []

    # 清理过期内存映射并返回指定会话的副本。
    def _memory_in_scope(self, scope):
        with self._lock:
            now = int(time())
            for key, values in list(self._memory.items()):
                remaining = {token: entry for token, entry in values.items() if entry.expires_at > now}
                if remaining:
                    self._memory[key] = remaining
                else:
                    self._memory.pop(key)
            return dict(self._memory.get(scope, {}))

    # 更新指定账号和会话的内存映射。
    def _save_memory(self, scope, entries):
        with self._lock:
            if entries:
                self._memory[scope] = entries
            else:
                self._memory.pop(scope, None)


# 将账号、会话、占位符和过期时间编码为认证附加数据。
def associated_data(profile_id, session_id, token, expires):
    return json.dumps([profile_id, session_id, token, expires], separators=(",", ":")).encode()


@dataclass(frozen=True)
class MappingEntry:
    value: str
    entity_type: str
    expires_at: int


class MappingSnapshot:
    # 保存本次请求开始时的会话映射快照。
    def __init__(self, store, profile, db, session_id, entries, cipher=None):
        self.store = store
        self.profile = profile
        self.db = db
        self.session_id = session_id
        self.entries = entries
        self.cipher = cipher

    # 返回占位符与原值的映射字典。
    def values(self):
        return {token: entry.value for token, entry in self.entries.items()}

    # 返回占位符与实体类型的映射字典。
    def types(self):
        return {token: entry.entity_type for token, entry in self.entries.items()}

    # 更新本次处理后的会话映射，并按配置加密持久化。
    def save(self, restore_values, types):
        expires = int(time()) + self.profile.mapping_ttl_seconds
        # 只有新映射设置有效期，复用旧占位符不会延长原有期限。
        added = {token: MappingEntry(value, types[token], expires)
                 for token, value in restore_values.items() if token not in self.entries}
        if self.cipher is None:
            entries = {token: self.entries[token] for token in restore_values if token in self.entries}
            entries.update(added)
            self.store._save_memory((self.profile.id, self.session_id), entries)
            return
        # 本轮撤销还原权限的占位符也要从持久化记录中删除。
        removed = self.entries.keys() - restore_values.keys()
        encrypted = []
        for token, entry in added.items():
            nonce = os.urandom(12)
            scope = associated_data(self.profile.id, self.session_id, token, entry.expires_at)
            ciphertext = self.cipher.encrypt(nonce, entry.value.encode("utf-8"), scope)
            encrypted.append((token, nonce + ciphertext, entry.expires_at, entry.entity_type))
        if removed or encrypted:
            self.db.update_mappings(self.session_id, removed=removed, added=encrypted)
