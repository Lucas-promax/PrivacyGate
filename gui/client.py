"""Connect the desktop to the local gateway and manage its own subprocess."""

import json
from pathlib import Path
import sys
from time import monotonic

from PySide6.QtCore import QObject, QProcess, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest


ROOT = Path(__file__).resolve().parents[1]
READY = frozenset({"local", "attached"})


class DesktopGateway(QObject):
    state_changed = Signal(str)

    # 设置本机网关地址、进程控制和健康检查定时器。
    def __init__(self, args, parent=None):
        super().__init__(parent)
        self.args = args
        self.origin = f"http://127.0.0.1:{args.port}"
        self.state = "checking"
        self.detail = ""
        self.last_output = ""
        self.auto_start = not args.connect_only
        self.probing = False
        self.deadline = 0
        self.http = QNetworkAccessManager(self)
        self.http.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(ROOT))
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.timer = QTimer(self, interval=1200)
        self.timer.timeout.connect(self.probe)

    # 返回当前网关的访问地址。
    @property
    def endpoint(self):
        return self.origin + "/v1"

    # 判断网关子进程是否由当前桌面端启动。
    @property
    def owns_process(self):
        return self.process.state() != QProcess.ProcessState.NotRunning

    # 更新服务状态并发送状态变更信号。
    def set_state(self, state, detail=""):
        if (state, detail) != (self.state, self.detail):
            self.state, self.detail = state, detail
            self.state_changed.emit(state)

    # 开始连接或启动本地网关。
    def begin(self):
        self.timer.start()
        self.probe()

    # 发起异步 HTTP 请求并将响应交给回调。
    def request(self, method, path, callback, *, body=None, token=None, timeout=15000):
        request = QNetworkRequest(QUrl(self.origin + path))
        request.setTransferTimeout(timeout)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        if token:
            request.setRawHeader(b"Authorization", f"Bearer {token}".encode("ascii"))
        if body is not None:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        data = b"" if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        reply = self.http.sendCustomRequest(request, method.encode("ascii"), data)

        # 解析响应状态、服务标识和 JSON 数据，释放网络对象后调用回调。
        def finished():
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
            service = any(bytes(name).lower() == b"x-privacygate-service" and bytes(value) == b"1"
                          for name, value in reply.rawHeaderPairs())
            try:
                payload = json.loads(bytes(reply.readAll()))
            except (ValueError, UnicodeError):
                payload = None
            reply.deleteLater()
            callback(status, payload, service)

        reply.finished.connect(finished)

    # 探测本地网关服务状态。
    def probe(self):
        if self.probing or self.state == "stopping":
            return
        self.probing = True
        self.request("GET", "/health", self.health, timeout=900)

    # 根据健康检查区分本地子进程、外部网关和端口占用。
    # 仅在允许自动启动且端口无响应时拉起网关。
    def health(self, status, payload, service):
        self.probing = False
        if self.state == "stopping":
            return
        # 同时核对专用响应头和响应体，避免把同端口的其他服务识别为网关。
        if status == 200 and service and payload == {"status": "ok"}:
            self.auto_start = False
            self.set_state("local" if self.owns_process else "attached")
        # 启动宽限期内继续探测，给子进程留出初始化时间。
        elif self.state == "starting" and self.owns_process and monotonic() < self.deadline:
            return
        elif status:
            self.auto_start = False
            self.set_state("occupied", f"{self.args.port} 端口上的服务未通过 PrivacyGate 健康检查。")
        elif self.auto_start:
            self.auto_start = False
            self.launch()
        elif self.owns_process:
            self.set_state("unresponsive", "网关进程未通过健康检查。可停止后重试。")
        elif self.state != "failed":
            self.set_state("offline")

    # 启动本地网关子进程。
    def launch(self):
        if self.owns_process or self.args.connect_only:
            self.probe()
            return
        self.last_output = ""
        self.deadline = monotonic() + 20
        arguments = ["-B", "-m", "gateway", "--port", str(self.args.port)]
        if self.args.data_dir:
            arguments.extend(("--data-dir", str(self.args.data_dir)))
        if self.args.manual_detectors:
            arguments.append("--manual-detectors")
        self.set_state("starting")
        self.process.start(sys.executable, arguments)

    # 停止由桌面端管理的网关进程。
    def stop(self):
        if self.owns_process:
            self.set_state("stopping")
            self.process.terminate()

    # 读取网关子进程的输出。
    def read_output(self):
        output = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.last_output = (self.last_output + output)[-4000:]

    # 处理网关进程结束事件。
    def process_finished(self, *_):
        self.read_output()
        if self.state == "stopping":
            self.set_state("offline")
        else:
            self.set_state("failed", self.last_output.strip() or "网关进程已退出。")
        self.probe()

    # 处理进程启动或运行错误。
    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.set_state("failed", self.process.errorString())
