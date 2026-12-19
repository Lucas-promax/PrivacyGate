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
        target = self.path(session["id"])
        with (self.directory / ".lock").open("a") as lock:
            flock(lock, LOCK_EX)
            session["updated_at"] = datetime.now(timezone.utc).isoformat()
            with NamedTemporaryFile("w", dir=self.directory, encoding="utf-8", delete=False) as f:
                json.dump(session, f, ensure_ascii=False, indent=2)
            Path(f.name).replace(target)
            for old in self.list()[MAX_SESSIONS:]:
                self.path(old["id"]).unlink(missing_ok=True)

    def load(self, session_id):
        """接收会话 ID，读取并返回会话字典，记录无效时抛出异常。"""
        session = json.loads(self.path(session_id).read_text(encoding="utf-8"))
        if (not isinstance(session, dict) or session.get("id") != session_id
                or not all(isinstance(session.get(k), str) for k in ("title", "workspace", "model", "updated_at"))
                or not isinstance(session.get("messages"), list)):
            raise ValueError("会话 ID 不匹配")
        return session

    def list(self):
        """返回按更新时间倒序排列的会话列表，跳过损坏记录。"""
        sessions = []
        for path in self.directory.glob("*.json"):
            try:
                sessions.append(self.load(path.stem))
            except (ValueError, OSError):
                continue
        return sorted(sessions, key=lambda s: s["updated_at"], reverse=True)

    def delete(self, session_id):
        """接收会话 ID，删除其记录文件，无返回值。"""
        self.path(session_id).unlink()
