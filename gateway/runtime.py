"""Process-wide admission control. Only aggregate load crosses account boundaries."""
from collections import Counter, deque
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
from logging.handlers import RotatingFileHandler
from threading import Condition, Event
from time import monotonic, time

from .errors import GatewayError, invalid
from .profiles import atomic_json

CURRENT = ContextVar("gateway_job", default=None)
LIMITS = {"detect": 1, "upstream": 1, "queue": 64, "timeout": 120}
MAXIMUM = {"detect": 16, "upstream": 64, "queue": 256, "timeout": 1800}


# 记录指定检测阶段的执行耗时。
@contextmanager
def measure(gate):
    job = CURRENT.get()
    start = monotonic()
    if job:
        job.meta["gate"] = gate
    try:
        yield
    finally:
        if job:
            with job.pool.cv:
                job.gates[gate] += (monotonic() - start) * 1000


class Runtime:
    # 初始化全局并发限制、等待队列和运行日志。
    def __init__(self, root):
        self.cv = Condition()
        self.jobs = {}
        self.waiting = []
        self.busy = Counter()
        self.events = deque(maxlen=2000)
        self.recent = deque(maxlen=200)
        self.path = root / "limits.json"
        self.limits = json.loads(self.path.read_text()) if self.path.exists() else LIMITS.copy()
        self.file = RotatingFileHandler(root / "runtime.log", maxBytes=1048576, backupCount=3, encoding="utf8")
        self.log(None, "gateway", "started")

    # 保存账号范围内的运行日志。
    def log(self, owner, module, event, key="", level="INFO"):
        row = dict(at=int(time()), module=module, event=event, id=key, level=level)
        with self.cv:
            self.events.append((owner, row))
            self.file.handle(logging.makeLogRecord({"msg": json.dumps(row)}))

    # 更新任务调度与资源限制配置。
    def configure(self, data):
        if not isinstance(data, dict) or data.keys() != LIMITS.keys() or any(
                type(v) is not int or not 1 <= v <= MAXIMUM[k] for k, v in data.items()):
            raise invalid("Invalid queue limits.")
        with self.cv:
            atomic_json(self.path, data)
            self.limits = data
            self.cv.notify_all()
            self.log(None, "scheduler", "limits_updated")

    # 返回当前任务及运行负载的监控数据。
    def snapshot(self, owner):
        with self.cv:
            return dict(limits=self.limits, busy=dict(self.busy), waiting=len(self.waiting),
                        jobs=[j.snapshot() for j in self.jobs.values() if j.owner == owner],
                        events=[e for p, e in self.events if p in (None, owner)][-500:],
                        recent=[r for p, r in self.recent if p == owner])

    # 请求取消指定账号的任务。
    def cancel(self, owner, key):
        with self.cv:
            job = self.jobs.get(key)
            if not job or job.owner != owner:
                raise GatewayError(404, "not_found", "Task is no longer active.")
            job.cancel.set()
            self.cv.notify_all()

    # 创建任务上下文并管理任务生命周期。
    @contextmanager
    def job(self, owner, key, client, session=None, stop=None, *, admit=True):
        job = Job(self, owner, key, client, session, stop)
        token = CURRENT.set(job)
        try:
            with self.cv:
                self.jobs[key] = job
            if admit:
                job.enter("detect")
            yield job
        except GatewayError as error:
            job.action = error.code
            raise
        except Exception:
            job.action = "internal_error"
            raise
        finally:
            CURRENT.reset(token)
            with self.cv:
                job.leave()
                self.jobs.pop(key, None)
                self.recent.appendleft((owner, job.snapshot()))
                level = "INFO" if job.action == "completed" else "WARN" if job.action.startswith("completed") else "ERROR"
                self.log(owner, "gateway", job.action, key, level)
                self.cv.notify_all()


class Job:
    # 记录任务归属、取消信号、阶段耗时和检测统计。
    def __init__(self, pool, owner, key, client, session, stop):
        self.pool, self.owner, self.key = pool, owner, key
        self.stop = stop or Event()
        self.cancel = Event()
        self.start = self.since = monotonic()
        self.stage = ""
        self.action = "completed"
        self.gates = Counter()
        self.times = Counter()
        self.session = session
        self.meta = dict(id=key, at=int(time()), client=client, session=session, hits={})
        self.lease = None
        self.partial = []

    # 返回当前任务的状态和性能指标。
    def snapshot(self):
        with self.pool.cv:
            now = monotonic()
            times = self.times.copy()
            if self.stage:
                times[self.stage] += (now - self.since) * 1000
            waiting = [j for j in self.pool.waiting if j.stage == self.stage]
            return dict(self.meta, stage=self.stage or self.action, elapsed=round((now-self.start)*1000),
                        position=waiting.index(self)+1 if self in waiting else 0,
                        times={k: round(v) for k, v in times.items()},
                        gates={k: round(v, 2) for k, v in self.gates.items()})

    # 检查任务是否取消或客户端是否断开。
    def check(self):
        if self.stop.is_set():
            raise GatewayError(408, "review_expired", "The client disconnected.")
        if self.cancel.is_set():
            raise GatewayError(408, "cancelled", "Task cancelled.")

    # 更新任务的运行阶段和相关状态。
    def change(self, stage):
        now = monotonic()
        if self.stage:
            self.times[self.stage] += (now-self.since)*1000
        self.stage, self.since = stage, now
        if stage:
            self.pool.log(self.owner, "scheduler", stage, self.key)

    # 释放当前阶段占用的调度资源。
    def leave(self):
        with self.pool.cv:
            if self.stage in ("detect", "upstream"):
                if self.stage == "detect" and self.lease:
                    self.lease = None  # The background worker now owns this slot.
                else:
                    self.pool.busy[self.stage] -= 1
            self.change("")
            self.pool.cv.notify_all()

    # 为后台检测保留工作资源，返回释放回调。
    def reserve_worker(self):
        # A timed-out model call keeps the slot, even if this request later
        # acquires a different slot to validate incoming tool arguments.
        lease = object()
        with self.pool.cv:
            if self.lease:
                return None
            self.lease = lease

        # 归还后台线程占用的检测名额，唤醒等待任务。
        def release():
            with self.pool.cv:
                if self.lease is lease:
                    self.lease = None
                else:
                    self.pool.busy["detect"] -= 1
                    self.pool.cv.notify_all()
        return release

    # 判断任务是否已取消或断开。
    def is_set(self):
        return self.cancel.is_set() or self.stop.is_set()

    # 切换任务阶段，先释放上一阶段的名额。
    # 检测和上游推理分别排队，按会话顺序、并发上限和等待时间决定是否放行。
    def enter(self, stage):
        p = self.pool
        with p.cv:
            self.leave()
            self.check()
            # 人工确认和文本还原不占用检测或上游推理名额。
            if stage in ("review", "restore"):
                self.change(stage)
                return
            self.change("wait_" + stage)
            p.waiting.append(self)
            p.cv.notify_all()
            try:
                while True:
                    self.check()
                    # 同一会话按请求顺序处理，其他会话可以越过被阻塞的队首任务。
                    blocked = self.session_blocked()
                    if not blocked and p.busy[stage] < p.limits[stage] and not any(
                            j.stage == self.stage and not j.session_blocked()
                            for j in p.waiting[:p.waiting.index(self)]):
                        break
                    if len(p.waiting) > p.limits["queue"]:
                        raise GatewayError(429, "queue_full", "Gateway queue full.")
                    if monotonic() - self.since >= p.limits["timeout"]:
                        raise GatewayError(429, "queue_timeout", "Gateway queue timeout.")
                    p.cv.wait(.15)
                p.busy[stage] += 1
                self.change(stage)
            finally:
                p.waiting.remove(self)
                p.cv.notify_all()

    # 判断同一会话是否存在阻塞当前任务的操作。
    def session_blocked(self):
        if self.session:
            for job in self.pool.jobs.values():
                if job is self:
                    break
                if job.owner == self.owner and job.session == self.session:
                    return True
        return False
