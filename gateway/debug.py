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
    reply: bytes | None = None
    changes: list[dict] = field(default_factory=list)
    change_chars: dict = field(default_factory=dict)
    incomplete: bool = False

    # 记录字段改写前后的文本，超长内容只保留首次变化附近的片段。
    def change(self, before, after, kind, outgoing):
        # Capture only edited fields, before protocol instructions are added.
        if before == after:
            return
        used, count = self.change_chars.get(outgoing, (0, 0))
        available = (2 * MAX_STAGE_CHARS - used) // 2
        if available <= 0 or count >= MAX_FINDINGS:
            self.incomplete = True
            return
        if max(len(before), len(after)) > available:
            self.incomplete = True
            # Keep the first edit even if it follows a long unchanged prefix.
            index = next((i for i, (a, b) in enumerate(zip(before, after)) if a != b),
                         min(len(before), len(after)))
            start = max(0, index - min(200, available // 4))
            before, after = before[start:start+available], after[start:start+available]
        self.changes.append(dict(before=before, after=after, kind=kind, outgoing=outgoing))
        self.change_chars[outgoing] = (used + len(before) + len(after), count + 1)

    # 清空字段变化记录和截断状态。
    def reset_changes(self):
        self.changes.clear()
        self.incomplete = False
        self.change_chars.clear()

    # 保存指定处理阶段的调试数据。
    def put(self, stage, value):
        if stage == "returned":
            self.reply = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        # Stop pretty-printing at the display limit, even for deeply nested tools.
        parts = []
        remaining = MAX_STAGE_CHARS
        for chunk in json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(value):
            parts.append(chunk[:remaining])
            remaining -= len(chunk)
            if remaining < 0:
                parts.append("\n… [truncated]")
                break
        self.stages[stage] = "".join(parts)

    # 记录检测命中的位置和类型等信息。
    def hit(self, gate, kind, value, entity_type=None, restorable=None, offset=None):
        if len(self.findings) >= MAX_FINDINGS:
            self.omitted_findings += 1
            return
        self.findings.append({"gate": gate, "field": kind, "value": excerpt(value, 300),
                              "entity_type": entity_type, "restorable": restorable, "offset": offset})


class DebugTraces:
    # 初始化按账号隔离的临时调试记录。
    def __init__(self):
        self._generation = {}
        self._records = OrderedDict()
        self._lock = Lock()

    # 从最早的记录开始清除过期项。
    def _prune(self, now):
        while self._records and next(iter(self._records.values()))[0] <= now:
            self._records.popitem(last=False)

    # 加锁清理过期调试数据。
    def prune(self):
        with self._lock:
            self._prune(monotonic())

    # 返回抓取设置，兼容旧客户端的清空请求。
    def settings(self, profile, enabled=None):
        with self._lock:
            self._prune(monotonic())
            # Legacy "off" requests clear this account's data, including in-flight
            # captures. Subsequent requests are always captured.
            if enabled is False:
                self._generation[profile] = self._generation.get(profile, 0) + 1
                for key in list(self._records):
                    if key[0] == profile:
                        del self._records[key]
            return {"enabled": True, "retention_seconds": CAPTURE_SECONDS, "max_traces": MAX_TRACES}

    # 读取当前账号的抓取版本，供请求结束时核对。
    def begin(self, profile):
        with self._lock:
            return self._generation.get(profile, 0)

    # 保存本次请求的调试详情，按时间和容量淘汰旧记录。
    def save(self, profile, request, generation, trace, *, action, hits, mapping_mode, session_id):
        record = dict(reply=trace.reply, stages=trace.stages, findings=trace.findings,
                      omitted_findings=trace.omitted_findings, action=action, hits=hits,
                      mapping_mode=mapping_mode, session_id=session_id,
                      changes=trace.changes, incomplete=trace.incomplete)
        with self._lock:
            now = monotonic()
            self._prune(now)
            # 清空记录时递增版本，防止清空前开始的请求稍后写回旧数据。
            if self._generation.get(profile, 0) != generation:
                return
            self._records[profile, request] = (now + CAPTURE_SECONDS, record)
            self._records.move_to_end((profile, request))
            while len(self._records) > MAX_TRACES:
                self._records.popitem(last=False)

    # 读取调试详情，导出时返回完整模型回复。
    def get(self, profile, request, *, export=False):
        with self._lock:
            self._prune(monotonic())
            item = self._records.get((profile, request))
        if item is None:
            raise GatewayError(404, "debug_trace_not_found", "No capture for this request.")
        expires, record = item
        if export:
            if record["reply"] is None:
                raise GatewayError(404, "result_missing", "该请求没有可导出的模型回复。")
            return {"request_id": request, "action": record["action"], "result": json.loads(record["reply"])}
        data = {k: v for k, v in record.items() if k != "reply"}
        data["remaining_seconds"] = max(0, expires - monotonic())
        return data
