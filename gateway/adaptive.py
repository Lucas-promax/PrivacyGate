"""Prioritize user input and keep model work bounded. L1 is never bypassed."""
from collections import OrderedDict
from copy import copy, deepcopy
from dataclasses import replace
from hashlib import sha256
from threading import Lock
from time import monotonic

from .continuity import DetectionTimeout
from .errors import GatewayError
from .memory import headroom, MIB, MAX_FIELD_CHARS, MAX_MODEL_CHARS, MAX_MODEL_FIELDS, uses_local_detector
from .privacy import TOKEN
from .runtime import measure

# Total wall time for advanced checks, including cold starts. A long tool
# transcript should not compete with the latest user message for that budget.
MODEL_SECONDS = 24
HISTORY_SECONDS = 5
MAX_AUX_CHARS = 512


class DetectionCache:
    """Small process-local cache of offsets, never text or session tokens."""
    # 初始化按最近使用顺序淘汰的检测缓存。
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = Lock()

    # 按缓存键读取有效的实体区间和语义检测状态。
    def get(self, key):
        with self.lock:
            entry = self.entries.get(key)
            if entry and monotonic() - entry[0] < 300:
                self.entries.move_to_end(key)
                return entry[1:]

    # 保存检测结果并限制缓存容量。
    def put(self, key, spans, semantic_clear):
        if len(spans) > 128:
            return
        with self.lock:
            self.entries[key] = (monotonic(), tuple(spans), semantic_clear)
            self.entries.move_to_end(key)
            if len(self.entries) > 256:
                self.entries.popitem(last=False)


class UserNER:
    """Only replay the exact user input. Rewrite rechecks still run live."""
    # 绑定用户原文和缓存，供本次实体检测复用。
    def __init__(self, backend, text, cached):
        self.backend, self.text, self.cached = backend, text, cached
        self.spans = None

    # 对完全相同的文本复用缓存，其余文本调用实际检测器。
    def detect(self, text):
        if text != self.text:
            return self.backend.detect(text)
        self.spans = self.cached[0] if self.cached else self.backend.detect(text)
        return list(self.spans)


class Adaptive:
    # 为单次请求设置检测预算、目标等级和降级统计。
    def __init__(self, gateway, job, route, version, models):
        self.models = models
        self.gateway, self.job, self.route = gateway, job, route
        self.scope = (job.owner, version)
        self.target = 3 if route.gate3_policies else 2
        self.ceiling = self.target
        self.deadline = monotonic() + MODEL_SECONDS
        self.ready = 1
        self.stats = dict(target=self.target, user=0, reused=0, history_l1=0, reason="")
        job.meta["adaptive"] = self.stats
        self.rules = replace(route, gate2=False, gate3_policies=(), semantic_refs=())
        self.entity = replace(route, gate3_policies=(), semantic_refs=())

    # 记录检测降级原因及运行日志。
    def note(self, reason):
        if reason and reason != self.stats["reason"]:
            self.stats["reason"] = reason
            self.job.pool.log(self.job.owner, "detector", reason, self.job.key, "WARN")

    # 按需启动实体检测器。
    def _ensure_uie(self, route):
        if self.ready < 2 and self.gateway.detectors:
            self.job.meta["gate"] = "gate2"
            self.gateway.detectors.ensure_gate2(route)

    # 对用户输入预先运行实体检测，返回区间列表。
    def _prefetch(self, context, text):
        # Secure entity offsets before Qwen can consume the remaining budget.
        self._ensure_uie(self.entity)
        self.job.check()
        with measure("gate2"):
            return context.engine.ner.detect(text)

    # 在独立上下文尝试指定检测等级，成功后同步字段及映射。
    def _attempt(self, field, context, level, cached, replay):
        # A timed-out worker cannot modify the live mapping, input or audit trace.
        trial = deepcopy(context, {id(context.engine): context.engine})
        trial.route = self.route if level == 3 else self.entity
        item = replace(field, owner=copy(field.owner))
        ner = None
        if field.kind == "user":
            trial.engine = copy(context.engine)
            ner = UserNER(context.engine.ner, field.owner[field.key], cached)
            trial.engine.ner = ner
        if replay:
            trial.route = self.entity

        # 按需启动检测器，在字段副本上尝试脱敏。
        def work():
            if self.ready < level and self.gateway.detectors and not replay:
                self._ensure_uie(trial.route)
                if level == 3:
                    self.job.meta["gate"] = "gate3"
                    self.gateway.detectors.ensure_gate3(trial.route)
            self.job.check()
            item.apply(trial, outgoing=True)

        if replay:
            work()
        else:
            self.gateway.continuity.run(level, work, max(.01, self.deadline - monotonic()))
            self.ready = max(self.ready, level)
        # 检测成功后才同时提交字段、映射和统计，超时线程只会改动副本。
        field.owner[field.key] = item.owner[item.key]
        clear = level == 3 and trial.counts["gate3"] == context.counts["gate3"]
        trial.route, trial.engine = context.route, context.engine
        context.__dict__.update(vars(trial))
        return ner.spans if ner else None, clear

    # 从最新用户消息开始，按剩余时间、文本长度和内存逐字段选择检测等级。
    # 优先复用缓存，模型不可用时逐级降到 Gate 1，结构字段命中仍会阻断。
    def fields(self, fields, context):
        users = [f for f in fields if f.kind == "user"]
        others = [f for f in fields if f.kind != "user"]
        large = sum(len(f.owner[f.key]) for f in others) > 2048
        field_limit = MAX_FIELD_CHARS if uses_local_detector(self.route, self.models) else MAX_MODEL_CHARS
        remaining = MAX_MODEL_CHARS
        slots = MAX_MODEL_FIELDS
        for index, field in enumerate(users[::-1] + others):
            self.job.check()
            text = field.owner[field.key]
            if not text.strip():
                continue
            user = field.kind == "user"
            # 最新用户输入优先使用总预算，其余字段共用最多 5 秒的剩余时间。
            if index == 1:
                self.deadline = min(self.deadline, monotonic() + HISTORY_SECONDS)
            # 缓存按账号、配置版本和原文摘要区分，规则变更后自动失效。
            key = (*self.scope, sha256(text.encode()).digest()) if user and len(text) <= field_limit else None
            cached = self.gateway.detection_cache.get(key) if key else None
            level = self.ceiling
            if not user and (large or len(text) > MAX_AUX_CHARS or field.kind == "metadata"):
                level = 1
                if field.kind != "metadata" and not self.stats["reason"]:
                    self.note("history_size")
            elif len(text) > field_limit:
                level = 1
                self.note("input_size")
            elif slots <= 0 or len(text) > remaining:
                level = 1
                self.note("history_size")
            elif level > 1:
                free = headroom()
                if free is not None and free < (512 if user else 768)*MIB:
                    if "gate2" not in self.models:
                        level = self.ceiling = 1
                        self.note("memory_pressure")
                    elif level == 3 and "gate3" not in self.models:
                        level = self.ceiling = 2
                        self.note("memory_pressure")
                if monotonic() >= self.deadline:
                    level = self.ceiling = 1
                    self.note("time_budget")

            # Cached UIE offsets remain useful even during a model outage.
            if cached and slots > 0 and len(text) <= remaining:
                level = self.target if cached[1] else max(2, level)
            if level > 1:
                slots -= 1
                remaining -= len(text)
            reused = bool(cached)
            while level > 1:
                try:
                    if level == 3 and user and not cached and not TOKEN.search(text):
                        try:
                            offsets = self.gateway.continuity.run(
                                2, lambda value=text: self._prefetch(context, value),
                                max(.01, self.deadline - monotonic()))
                        except (TimeoutError, DetectionTimeout, GatewayError):
                            raise
                        except Exception:
                            self.note("detector_unavailable")
                            self.ceiling = level = 1
                            continue
                        cached = (offsets, False)
                        self.ready = max(self.ready, 2)
                    replay = bool(cached and (level == 2 or cached[1]))
                    spans, clear = self._attempt(field, context, level, cached, replay)
                except GatewayError as exc:
                    # A positive structural finding is not a detector outage.
                    if exc.code not in {"detector_unavailable", "gate3_unavailable", "gate3_error",
                                        "invalid_analysis", "invalid_rewrite"}:
                        raise
                    self.note(exc.code)
                    level -= 1
                    self.ceiling = min(self.ceiling, level)
                    continue
                except (DetectionTimeout, TimeoutError):
                    self.note("time_budget")
                    if self.gateway.detectors:
                        self.gateway.detectors.retire(self.job.meta.get("gate", "gate2"))
                    self.ceiling = 1
                    # 语义检测超时后，已有实体区间仍可用于脱敏。
                    level = 2 if cached and level == 3 else 1
                    continue
                if reused:
                    self.stats["reused"] += 1
                if user and spans is not None and (not replay or not reused):
                    self.gateway.detection_cache.put(key, spans, clear)
                break
            else:
                context.route = self.rules
                field.apply(context, outgoing=True)
            if index == 0 and user:
                self.stats["user"] = level
            elif level == 1 and field.kind != "metadata":
                self.stats["history_l1"] += 1
        # Response tool arguments can include entire files. Validate them with
        # rules plus all known mappings, without restarting local models.
        context.route = self.rules

    # 返回需要告知客户端的实际降级状态。
    def status(self):
        if 0 < self.stats["user"] < self.target:
            return "l" + str(self.stats["user"])
        if self.stats["history_l1"]:
            return "history_l1"
