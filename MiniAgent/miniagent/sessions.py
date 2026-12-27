import json
from tempfile import NamedTemporaryFile
from fcntl import flock, LOCK_EX
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import DATA_ROOT


MAX_SESSIONS = 10


class SessionStore:
    def __init__(self, directory=None):
        """接收可选存储目录并创建目录，默认使用安装位置下的 sessions。"""
        self.directory = Path(directory) if directory else DATA_ROOT / "sessions"
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    def path(self, session_id):
        """校验会话 ID，返回对应 JSON 路径，非法 ID 抛出异常。"""
        if not re.fullmatch(r"[a-f0-9]{12}", session_id):
            raise ValueError("会话 ID 应为完整的 12 位 ID")
        return self.directory / f"{session_id}.json"

    def create(self, workspace, model):
        """接收工作区和模型别名，创建、保存并返回空会话字典。"""
        session = {"id": uuid.uuid4().hex[:12], "workspace": str(Path(workspace).resolve()),
                   "model": model, "messages": [], "title": "新会话"}
        self.save(session)
        return session

    def save(self, session):
        """接收会话字典，更新时间并通过临时文件替换保存，无返回值。"""
        with (self.directory / ".lock").open("a") as lock:
            flock(lock, LOCK_EX)
            self._save(session)

    # 在持锁状态下原子替换会话文件，按最近更新时间维护可见列表。
    def _save(self, session, *, restore=False):
        target = self.path(session["id"])
        session["updated_at"] = datetime.now(timezone.utc).isoformat()
        with NamedTemporaryFile("w", dir=self.directory, encoding="utf-8", delete=False) as f:
            json.dump(session, f, ensure_ascii=False, indent=2)
        Path(f.name).replace(target)
        if restore:
            target.with_suffix(".hidden").unlink(missing_ok=True)
        # 超出最近列表上限的会话只加隐藏标记，仍可恢复。
        for old in self.list()[MAX_SESSIONS:]:
            self.path(old["id"]).with_suffix(".hidden").touch(mode=0o600)

    def load(self, session_id):
        """接收会话 ID，读取并返回会话字典，记录无效时抛出异常。"""
        session = json.loads(self.path(session_id).read_text(encoding="utf-8"))
        if (not isinstance(session, dict) or session.get("id") != session_id
                or not all(isinstance(session.get(k), str) for k in ("title", "workspace", "model", "updated_at"))
                or not isinstance(session.get("messages"), list)):
            raise ValueError("会话 ID 不匹配")
        return session

    def list(self, *, hidden=False):
        """默认返回可见会话。查看隐藏项时只保留摘要，避免同时载入所有历史正文。"""
        sessions = []
        for path in self.directory.glob("*.hidden" if hidden else "*.json"):
            if not hidden and path.with_suffix(".hidden").exists():
                continue
            try:
                session = self.load(path.stem)
            except (ValueError, OSError):
                continue
            if hidden:
                session = {k: session[k] for k in ("id", "model", "workspace", "title", "updated_at")}
            sessions.append(session)
        return sorted(sessions, key=lambda s: s["updated_at"], reverse=True)

    def delete(self, session_id):
        """只写隐藏标记，保留原始会话文件和工作区。"""
        target = self.path(session_id)
        with (self.directory / ".lock").open("a") as lock:
            flock(lock, LOCK_EX)
            if not target.is_file():
                raise FileNotFoundError("会话不存在")
            target.with_suffix(".hidden").touch(mode=0o600)

    def restore(self, session_id):
        """恢复到最近列表，列表满时自动隐藏最早的会话。"""
        target = self.path(session_id)
        with (self.directory / ".lock").open("a") as lock:
            flock(lock, LOCK_EX)
            if target.with_suffix(".hidden").exists():
                self._save(self.load(session_id), restore=True)
            elif not target.is_file():
                raise FileNotFoundError("会话不存在")
