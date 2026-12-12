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

    @property
    def endpoint(self):
        return self.origin + "/v1"

    @property
    def owns_process(self):
        return self.process.state() != QProcess.ProcessState.NotRunning

    def set_state(self, state, detail=""):
        if (state, detail) != (self.state, self.detail):
            self.state, self.detail = state, detail
            self.state_changed.emit(state)

    def begin(self):
        self.timer.start()
        self.probe()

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

    def probe(self):
        if self.probing or self.state == "stopping":
            return
        self.probing = True
        self.request("GET", "/health", self.health, timeout=900)

    def health(self, status, payload, service):
        self.probing = False
        if self.state == "stopping":
            return
        if status == 200 and service and payload == {"status": "ok"}:
            self.auto_start = False
            self.set_state("local" if self.owns_process else "attached")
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

    def stop(self):
        if self.owns_process:
            self.set_state("stopping")
            self.process.terminate()

    def read_output(self):
        output = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.last_output = (self.last_output + output)[-4000:]

    def process_finished(self, *_):
        self.read_output()
        if self.state == "stopping":
            self.set_state("offline")
        else:
            self.set_state("failed", self.last_output.strip() or "网关进程已退出。")
        self.probe()

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.set_state("failed", self.process.errorString())
