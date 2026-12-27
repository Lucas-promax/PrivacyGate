"""Start repository-local UIE and Qwen processes when a route needs them."""

import os
from pathlib import Path
import subprocess
from threading import Event, Lock, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx

from .errors import GatewayError
from .runtime import CURRENT
from .memory import headroom, MIB

PROJECT = Path(__file__).resolve().parent.parent


class DetectorRuntime:
    # 管理本地检测器子进程并启动内存监控。
    def __init__(self, profiles, client: httpx.Client):
        self.profiles = profiles
        self.client = client
        self.processes = {}
        self.lock = Lock()
        self.stopping = Event()
        self.cooldown = {}
        self.watcher = Thread(target=self._watch, name="detector-memory", daemon=True)
        self.watcher.start()

    # 监控检测器子进程状态。
    def _watch(self):
        # Only manage children started here. Never kill an external service.
        while not self.stopping.wait(.1):
            if not any(p.poll() is None for p in self.processes.copy().values()):
                continue
            available = headroom()
            if available is not None and available < 256 * MIB:
                for level in ("gate3", "gate2"):
                    if self.retire(level):
                        break

    # 停止指定检测器运行实例。
    def retire(self, level):
        process = self.processes.get(level)
        if not process or process.poll() is not None:
            return False
        self.cooldown[level] = monotonic() + 60
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        return True

    # 按路由配置准备所需的本地检测器。
    def ensure(self, route):
        self.ensure_gate2(route)
        self.ensure_gate3(route)

    # 按需启动并等待 UIE 服务就绪。
    def ensure_gate2(self, route):
        if route.gate2:
            url = self.profiles.gate2.url.rstrip("/")
            port = self._port(url, "")
            command = [str(PROJECT / "conda_envs/uie/bin/python"), "-B", "-m", "gateway.uie_worker",
                       "--port", str(port), "--device", os.environ.get("PRIVACYGATE_UIE_DEVICE", "cpu")]
            self._ensure("gate2", url + "/health", command if port else None)

    # 按需启动并等待本地千问服务就绪。
    def ensure_gate3(self, route):
        if route.gate3_policies:
            url = self.profiles.gate3.base_url.rstrip("/")
            port = self._port(url, "/v1")
            command = ["bash", str(PROJECT / "models/scripts/qwen3/serve.sh")]
            env = {**os.environ, "GATE3_PORT": str(port), "GATE3_GPU_LAYERS": os.environ.get("GATE3_GPU_LAYERS", "0")}
            default_model = self.profiles.gate3.model == "qwen3-4b-instruct-2507"
            self._ensure("gate3", url.removesuffix("/v1") + "/health", command if port and default_model else None, env)

    # 解析检测器服务端口。
    @staticmethod
    def _port(url, path):
        parts = urlsplit(url)
        if parts.scheme == "http" and parts.hostname == "127.0.0.1" and parts.path == path:
            return parts.port or 80
        return None

    # 探测本地检测服务是否已就绪。
    def _probe(self, url):
        try:
            status = self.client.get(url, timeout=1).status_code
        except httpx.HTTPError:
            return None
        return status

    # 先探测服务，未启动时按需检查内存并拉起本地进程。
    # 等待健康检查通过，进程异常退出或启动超时时返回服务不可用错误。
    def _ensure(self, level, url, command, env=None):
        job = CURRENT.get()

        # 将检测器状态写入当前任务的运行日志。
        def report(event):
            if job:
                job.pool.log(job.owner, "detector", f"{level}_{event}", job.key)

        with self.lock:
            if self.stopping.is_set() or monotonic() < self.cooldown.get(level, 0):
                report("cooldown")
                raise self._unavailable(level)
            old = self.processes.get(level)
            if old and old.poll() is not None:
                self.processes.pop(level)
                if old.returncode and not self.cooldown.pop(level, None):
                    self.cooldown[level] = monotonic() + 60
                    report("exited")
                    raise self._unavailable(level)
            state = self._probe(url)
            if state == 200:
                return
            if state is None and command:
                # Estimated cold-start working sets, not machine-wide caps.
                available = headroom()
                # Qwen uses a file-backed mmap. Account for KV cache, compute
                # buffers and active pages separately from reclaimable weights.
                required = (2560 if level == "gate2" else 1792) * MIB
                if available is not None and available < required:
                    report("low_memory")
                    raise GatewayError(503, "detector_unavailable", "Insufficient memory to load detector.")
                folder = self.profiles.root / "detectors"
                folder.mkdir(mode=0o700, exist_ok=True)
                process = self.processes.get(level)
                if process is None or process.poll() is not None:
                    try:
                        report("starting")
                        path = folder / f"{level}.log"
                        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                        with os.fdopen(fd, "ab") as log:
                            child = subprocess.Popen(
                                command, cwd=PROJECT, env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT,
                            )
                        self.processes[level] = child
                        # Prefer losing a replaceable worker over the gateway if
                        # a native allocation outruns the pressure monitor.
                        try:
                            Path(f"/proc/{child.pid}/oom_score_adj").write_text("800")
                        except OSError:
                            report("oom_priority_unavailable")
                    except OSError:
                        raise self._unavailable(level) from None
            # 健康检查返回 503 表示服务仍在加载，继续等待即可。
            elif state != 503:
                raise self._unavailable(level)

            deadline = monotonic() + 45
            while not self.stopping.is_set() and monotonic() < deadline:
                if self._probe(url) == 200:
                    report("ready")
                    return
                process = self.processes.get(level)
                if process and process.poll() is not None:
                    break
                sleep(.25)
            self.retire(level)
            raise self._unavailable(level)

    # 构造检测服务不可用的统一错误。
    @staticmethod
    def _unavailable(level):
        return GatewayError(503, "detector_unavailable",
                            f"{level.upper()} is unavailable. Check its local service or the detector log.")

    # 清理本地检测器子进程。
    def close(self):
        self.stopping.set()
        self.watcher.join(timeout=2)
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
