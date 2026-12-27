"""Optional inference history, separate from audit and portable exports."""
import json
import os
import re
from time import time

from cryptography.exceptions import InvalidTag

from ..errors import GatewayError, invalid

DEFAULT = {"mode": "basic", "days": 30}
MODES = ("off", "basic", "masked", "full")


class History:
    # 绑定账号数据库和历史详情加密器。
    def __init__(self, accounts, profile):
        self.db = accounts.profiles.db(profile)
        self.vault = accounts.vault
        self.profile = profile

    # 读取或更新账号的历史记录保存模式与保留天数。
    def options(self, data=None):
        with self.db.connect() as db:
            if data is not None:
                if (not isinstance(data, dict) or data.keys() != DEFAULT.keys() or data["mode"] not in MODES
                        or type(data["days"]) is not int
                        or not 1 <= data["days"] <= 365):
                    raise invalid("Invalid history settings.")
                db.execute("INSERT OR REPLACE INTO history_options VALUES (1,?)", (json.dumps(data),))
            row = db.execute("SELECT data FROM history_options").fetchone()
            saved = json.loads(row[0]) if row else DEFAULT
            return {key: saved[key] for key in DEFAULT}

    # 按历史保留设置清理记录。
    def prune(self):
        cutoff = time() - self.options()["days"] * 86400
        with self.db.connect() as db:
            db.execute("DELETE FROM history WHERE kind='task' AND at < ?", (cutoff,))

    # 将指定类型和 ID 的历史详情加密保存，并写入摘要。
    def save(self, kind, key, summary, content):
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise invalid("Invalid history ID.")
        nonce = os.urandom(12)
        aad = f"history/{self.profile}/{kind}/{key}".encode()
        payload = nonce + self.vault.encrypt(nonce, json.dumps(content, ensure_ascii=False).encode(), aad)
        with self.db.connect() as db:
            db.execute("INSERT OR REPLACE INTO history VALUES (?,?,?,?,?)",
                       (kind, key, time(), json.dumps(summary), payload))

    # 根据保存模式写入任务指标和允许保存的推理数据。
    def record(self, job, mode, trace, fallback, archive):
        current = self.options()["mode"]
        # 请求执行中可能调整保存设置，按开始和结束时较严格的模式记录。
        mode = MODES[min(MODES.index(mode), MODES.index(current))]
        if mode == "off":
            return
        content = {}
        if trace and mode == "full":
            content = {"stages": dict(trace.stages), "findings": trace.findings, "omitted": trace.omitted_findings}
            # 流式回复中断时，完整历史仍可展示已经发出的正文。
            if job.partial and "returned" not in archive:
                content["partial"] = "".join(job.partial)
        elif trace and mode == "masked" and not fallback and job.action != "completed_gate3_ignored":
            # Never persist raw/partial fallback requests or upstream error bodies here.
            if job.action.startswith("completed"):
                content["stages"] = {k: trace.stages[k] for k in ("forwarded", "upstream_reply") if k in trace.stages}
        if "stages" in content:
            for key, value in archive.items():
                if mode == "full" or key in ("forwarded", "upstream_reply"):
                    content["stages"][key] = json.dumps(value, ensure_ascii=False, indent=2)
        self.save("task", job.key, dict(job.snapshot(), stage=job.action, mode=mode), content)

    # 分页查询账号的推理历史列表。
    def rows(self, kind, offset):
        self.prune()
        with self.db.connect() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT summary FROM history WHERE kind=? ORDER BY at DESC LIMIT 200 OFFSET ?", (kind, offset))]

    # 读取单条推理历史的详细信息。
    def read(self, kind, key):
        self.prune()
        with self.db.connect() as db:
            row = db.execute("SELECT summary, payload FROM history WHERE kind=? AND id=?", (kind, key)).fetchone()
        if not row:
            raise GatewayError(404, "not_found", "History item unavailable.")
        aad = f"history/{self.profile}/{kind}/{key}".encode()
        try:
            content = json.loads(self.vault.decrypt(row[1][:12], row[1][12:], aad))
        except InvalidTag:
            raise GatewayError(503, "storage_error", "Unable to unlock history.") from None
        return {**json.loads(row[0]), "detail": content}

    # 删除指定的历史任务记录。
    def delete_tasks(self, keys):
        with self.db.connect() as db:
            db.executemany("DELETE FROM history WHERE kind='task' AND id=?", [(key,) for key in keys])

    # 按记录类型和 ID 删除历史记录，支持删除该类型的全部记录。
    def delete(self, kind, key):
        with self.db.connect() as db:
            db.execute("DELETE FROM history WHERE kind=? AND (id=? OR ?='all')", (kind, key, key))
