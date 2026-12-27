"""Local scan jobs have no access to gateway credentials."""
from threading import Event
from time import monotonic

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLineEdit, QTabWidget

from detection.repository import MAX_ROWS, scan_repository
from .widgets import button, card, fill_table, label, page, table


class ScanSignals(QObject):
    progress = Signal(str)
    finished = Signal(object)


class ScanJob(QRunnable):
    # 初始化扫描路径、取消信号和进度通知。
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.stop = Event()
        self.signals = ScanSignals()
        self.last = 0

    # 将后台扫描进度传递给界面。
    def progress(self, count, matches, name):
        # 限制进度更新频率，避免大量小文件产生过多界面事件。
        if monotonic() - self.last > .15:
            self.last = monotonic()
            self.signals.progress.emit(f"已扫描 {count} 个文件 · {matches} 处命中 · {name}")

    # 执行本地仓库扫描并发送结果或错误信号。
    def run(self):
        try:
            result = scan_repository(self.path, cancelled=self.stop.is_set, progress=self.progress)
        except (ValueError, OSError, RuntimeError):
            result = "无法扫描，请检查路径、权限和文件类型。"
        except Exception:
            result = "检测器运行出错，扫描未完成。"
        self.signals.finished.emit(result)


class Scanner(QObject):
    # 创建本地扫描界面和结果表格。
    def __init__(self, app):
        super().__init__(app)
        self.job = None
        self.view, layout = page("仓库静态扫描", "仅在本机运行 L1 规则。结果显示位置和类型，不展示匹配原文。")
        frame, box = card("扫描范围")
        row = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setPlaceholderText("输入目录或文件路径")
        self.path.returnPressed.connect(self.start)
        self.path.textChanged.connect(self.reset_results)
        row.addWidget(self.path, 1)
        self.directory = button("选目录", lambda: self.choose(True))
        self.file = button("选文件", lambda: self.choose(False))
        row.addWidget(self.directory)
        row.addWidget(self.file)
        box.addLayout(row)
        box.addWidget(label("递归读取文本及隐藏文件。跳过版本库、常见依赖和缓存目录、符号链接及超过 10 MiB 的文件。", "muted", wrap=True))
        row = QHBoxLayout()
        self.status = label("等待扫描", "muted", wrap=True)
        row.addWidget(self.status, 1)
        self.action = button("开始扫描", self.toggle, "primary")
        row.addWidget(self.action)
        box.addLayout(row)
        layout.addWidget(frame)
        tabs = QTabWidget()
        self.hits = table(("相对路径", "行", "列", "隐私类型", "规则", "状态"))
        self.issues = table(("相对路径", "跳过原因"))
        tabs.addTab(self.hits, "检测结果")
        tabs.addTab(self.issues, "跳过记录")
        tabs.setMinimumHeight(300)
        layout.addWidget(tabs, 1)

    # 选择需要扫描的本地目录。
    def choose(self, directory):
        path = (QFileDialog.getExistingDirectory(self.view, "选择扫描目录") if directory else
                QFileDialog.getOpenFileName(self.view, "选择文本文件")[0])
        if path:
            self.path.setText(path)

    # 当前无任务时启动扫描，有任务时请求停止。
    def toggle(self):
        if self.job:
            self.job.stop.set()
            self.status.setText("正在停止，等待当前文件完成…")
        else:
            self.start()

    # 更新扫描期间的控件状态。
    def busy(self, running):
        for widget in (self.path, self.directory, self.file):
            widget.setEnabled(not running)
        self.action.setText("停止扫描" if running else "开始扫描")

    # 清空当前扫描数据。
    def clear(self):
        if self.job:
            self.job.stop.set()
            self.job = None
        self.busy(False)
        self.path.clear()
        self.reset_results()

    # 重置扫描结果表格及统计信息。
    def reset_results(self):
        self.status.setText("等待扫描")
        fill_table(self.hits, [])
        fill_table(self.issues, [])

    # 根据选择的目录和规则启动后台扫描。
    def start(self):
        if self.job:
            return
        if not self.path.text().strip():
            self.status.setText("请先指定目录或文件。")
            return
        self.job = ScanJob(self.path.text())
        self.job.signals.progress.connect(self.progress)
        self.job.signals.finished.connect(self.finished)
        self.busy(True)
        self.status.setText("准备扫描…")
        fill_table(self.hits, [])
        fill_table(self.issues, [])
        QThreadPool.globalInstance().start(self.job)

    # 更新扫描进度展示。
    @Slot(str)
    def progress(self, message):
        if self.job and self.sender() == self.job.signals and not self.job.stop.is_set():
            self.status.setText(message)

    # 将后台扫描结果填入界面。
    @Slot(object)
    def finished(self, report):
        # 清空或重新开始扫描后，忽略上一轮迟到的完成信号。
        if not self.job or self.sender() != self.job.signals:
            return
        self.job = None
        self.busy(False)
        if isinstance(report, str):
            self.status.setText(report)
            return
        fill_table(self.hits, report.rows)
        fill_table(self.issues, report.issues)
        state = "已停止" if report.cancelled else "已完成"
        limit = f" · 每表仅展示前 {MAX_ROWS} 条" if max(report.matches, report.skipped) > MAX_ROWS else ""
        self.status.setText(f"{state} · 扫描 {report.scanned} 个文件 · {report.affected} 个文件命中 "
                            f"{report.matches} 处 · 跳过 {report.skipped} 项{limit}")
