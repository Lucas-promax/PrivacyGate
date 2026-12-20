"""Short-lived, account-scoped capture for the local desktop debugger."""

from collections import OrderedDict
from dataclasses import dataclass, field
import json
from threading import Lock
from time import monotonic

from .errors import GatewayError

CAPTURE_SECONDS = 15 * 60
MAX_TRACES = 32
MAX_STAGE_CHARS = 24000
MAX_FINDINGS = 100


# 截取用于调试展示的文本片段。
def excerpt(text, limit):
    return text if len(text) <= limit else text[:limit] + "\n… [truncated]"


@dataclass
class Trace:
    stages: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    tokens: dict = field(default_factory=dict)
    omitted_findings: int = 0
    reply: dict | None = None

    # 保存指定处理阶段的调试数据。
    def put(self, stage, value):
        if stage == "returned":
            self.reply = value
        self.stages[stage] = excerpt(json.dumps(value, ensure_ascii=False, indent=2), MAX_STAGE_CHARS)

    # 记录检测命中的位置和类型等信息。
    def hit(self, gate, kind, value, entity_type=None, restorable=None, offset=None):
        if len(self.findings) >= MAX_FINDINGS:
            self.omitted_findings += 1
            return
        self.findings.append({"gate": gate, "field": kind, "value": excerpt(value, 300),
                              "entity_type": entity_type, "restorable": restorable, "offset": offset})


class DebugTraces:
    def __init__(self):
        self._enabled = {}
        self._records = OrderedDict()
        self._lock = Lock()

    # 清理过期调试记录。
    def _prune(self, now):
        self._enabled = {profile: until for profile, until in self._enabled.items() if until > now}
        expired = [key for key in self._records if key[0] not in self._enabled]
        for key in expired:
            del self._records[key]

    def prune(self):
        with self._lock:
            self._prune(monotonic())

    # 查询或修改账号的调试抓取设置。
    def settings(self, profile, enabled=None):
        now = monotonic()
        with self._lock:
            self._prune(now)
            if enabled is True:
                # Renewing starts a fresh capture. In-flight work from the old capture is discarded.
                self._enabled.pop(profile, None)
                self._prune(now)
                self._enabled[profile] = now + CAPTURE_SECONDS
            elif enabled is False:
                self._enabled.pop(profile, None)
                self._prune(now)
            return {"enabled": profile in self._enabled,
                    "remaining_seconds": round(max(0, self._enabled.get(profile, now) - now))}

    # 检查当前账号是否启用调试抓取。
    def begin(self, profile):
        with self._lock:
            self._prune(monotonic())
            return self._enabled.get(profile)

    # 保存本次请求的调试记录。
    def save(self, profile, request, generation, trace, *, action, hits, mapping_mode, session_id):
        with self._lock:
            self._prune(monotonic())
            if self._enabled.get(profile) != generation:
                return
            self._records[profile, request] = {"reply": trace.reply, "stages": trace.stages, "findings": trace.findings,
                                               "omitted_findings": trace.omitted_findings,
                                               "action": action, "hits": hits, "mapping_mode": mapping_mode,
                                               "session_id": session_id}
            while len(self._records) > MAX_TRACES:
                self._records.popitem(last=False)

    # 查询指定账号和请求对应的调试记录。
    def get(self, profile, request, *, export=False):
        with self._lock:
            self._prune(monotonic())
            record = self._records.get((profile, request))
            if record is None:
                raise GatewayError(404, "debug_trace_not_found", "No capture for this request.")
            if export:
                if record["reply"] is None:
                    raise GatewayError(404, "result_missing", "该请求没有可导出的模型回复。")
                return {"request_id": request, "action": record["action"], "result": record["reply"]}
            return {k: v for k, v in record.items() if k != "reply"}
