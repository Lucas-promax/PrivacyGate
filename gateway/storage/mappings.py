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
    def __init__(self):
        self._lock = Lock()
        self._memory = {}

    @staticmethod
    def mode(profile):
        if profile.mapping_mode == "persistent" and cipher_for(profile) is None:
            return "request"
        return profile.mapping_mode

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
        except (InvalidTag, UnicodeError, ValueError):
            return "request", None
        return "persistent", MappingSnapshot(self, profile, db, session_id, entries, cipher)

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

    def _save_memory(self, scope, entries):
        with self._lock:
            if entries:
                self._memory[scope] = entries
            else:
                self._memory.pop(scope, None)


def associated_data(profile_id, session_id, token, expires):
    return json.dumps([profile_id, session_id, token, expires], separators=(",", ":")).encode()


@dataclass(frozen=True)
class MappingEntry:
    value: str
    entity_type: str
    expires_at: int


class MappingSnapshot:
    def __init__(self, store, profile, db, session_id, entries, cipher=None):
        self.store = store
        self.profile = profile
        self.db = db
        self.session_id = session_id
        self.entries = entries
        self.cipher = cipher

    def values(self):
        return {token: entry.value for token, entry in self.entries.items()}

    def types(self):
        return {token: entry.entity_type for token, entry in self.entries.items()}

    def save(self, restore_values, types):
        expires = int(time()) + self.profile.mapping_ttl_seconds
        added = {token: MappingEntry(value, types[token], expires)
                 for token, value in restore_values.items() if token not in self.entries}
        if self.cipher is None:
            entries = {token: self.entries[token] for token in restore_values if token in self.entries}
            entries.update(added)
            self.store._save_memory((self.profile.id, self.session_id), entries)
            return
        removed = self.entries.keys() - restore_values.keys()
        encrypted = []
        for token, entry in added.items():
            nonce = os.urandom(12)
            scope = associated_data(self.profile.id, self.session_id, token, entry.expires_at)
            ciphertext = self.cipher.encrypt(nonce, entry.value.encode("utf-8"), scope)
            encrypted.append((token, nonce + ciphertext, entry.expires_at, entry.entity_type))
        if removed or encrypted:
            self.db.update_mappings(self.session_id, removed=removed, added=encrypted)
