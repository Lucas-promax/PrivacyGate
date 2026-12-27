"""Account-scoped live operations, application events and task history."""
from math import ceil
from pathlib import Path
from time import time
import json

from PySide6.QtCore import QProcess, QTimer
from PySide6.QtWidgets import QAbstractItemView, QCheckBox, QLineEdit, QMessageBox, QSizePolicy, QSpinBox, QTabWidget

from gateway.runtime import MAXIMUM
from gateway.storage.history import MODES
from .agent import AgentPage
from .dashboard import Dashboard, adaptive_summary
from .files import save_dialog
from .widgets import ACTIONS, row, SelectBox, button, date_time, editor, fill_table, hit_summary, label, page, table


STATES = dict(ACTIONS, detect="隐私检测", upstream="上游推理", wait_detect="等待检测", wait_upstream="等待推理",
              review="人工确认", restore="回填", queue_full="队列已满", queue_timeout="排队超时", cancelled="已取消")


# 将结构化数据转换为易读的格式化文本。
def pretty(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


# 将任务性能指标转换为界面展示数据。
def metrics(data):
    limits, busy = data["limits"], data["busy"]
    return (f'检测  {busy.get("detect", 0)} / {limits["detect"]}      上游  {busy.get("upstream", 0)} / {limits["upstream"]}'
            f'      排队  {data["waiting"]} / {limits["queue"]}')


# 创建具有限制范围的数值输入控件。
def spin(maximum):
    box = QSpinBox()
    box.setRange(1, maximum)
    return box


class HistoryPage:
    # 创建任务历史列表、筛选控件和详情区。
    def __init__(self, app):
        self.app = app
        self.view, layout = page("任务历史", "按账号保存。脱敏档包含上游回复，仍可能含敏感信息。完整档包含原文，导出为明文。")
        self.mode = SelectBox()
        self.mode.addItems(["关闭", "基础记录", "脱敏记录", "完整记录 · 加密"])
        self.days = spin(365)
        self.days.setSuffix(" 天")
        self.days.setMaximumWidth(105)
        row(layout, self.mode, self.days, button("保存设置", self.save, "primary"),
            button("导出选中项", self.export), button("删除选中项", self.delete),
            button("清空任务历史", lambda: self.delete(True)))
        self.search = QLineEdit()
        self.search.setPlaceholderText("本页筛选 · 日期 / 客户端 / 路由 / 状态 / 会话 ID")
        self.search.textChanged.connect(self.filter)
        self.group = QCheckBox("按会话排列")
        self.group.toggled.connect(self.filter)
        self.number = label("")
        row(layout, self.search, self.group, button("上一页", lambda: self.load(-200)), self.number,
            button("下一页", lambda: self.load(200)), button("刷新", self.enter))
        self.grid = table(["时间", "会话", "客户端", "模型", "结果", "命中 1/2/3", "耗时"], stretch=3)
        self.grid.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.currentCellChanged.connect(self.select)
        layout.addWidget(self.grid, 2)
        self.dashboard = Dashboard()
        self.detail = editor("选择记录查看各阶段数据。", readonly=True, height=180)
        self.tabs = QTabWidget()
        self.tabs.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.tabs.setMinimumHeight(320)
        self.tabs.addTab(self.dashboard.view, "隐私可视化")
        self.tabs.addTab(self.detail, "任务详情")
        layout.addWidget(self.tabs, 3)
        self.clear()

    # 清空历史任务页面状态。
    def clear(self):
        self.load_id = object()
        self.items = []
        self.offset = 0
        self.dashboard.clear()
        self.tabs.setCurrentIndex(0)
        self.search.clear()
        self.mode.setCurrentIndex(1)
        self.days.setValue(30)
        self.filter()

    # 加载账号的推理历史及保存设置。
    def enter(self):
        # 将历史保存模式和保留天数填入表单。
        def loaded(data):
            self.mode.setCurrentIndex(MODES.index(data["mode"]))
            self.days.setValue(data["days"])
        self.app.request("GET", "/account/history", callback=loaded)
        self.load()

    # 保存推理历史记录配置。
    def save(self):
        data = dict(mode=MODES[self.mode.currentIndex()], days=self.days.value())
        # 保存设置后重新加载历史列表。
        def saved(_):
            self.app.notice("已保存。缩短保留期会清理过期的推理任务。")
            self.load()
        self.app.request("PUT", "/account/history", body=data, callback=saved)

    # 查询并显示历史任务列表。
    def load(self, delta=0):
        offset = max(0, self.offset+delta)
        load_id = self.load_id = object()
        # 处理分页结果，当前页为空时回退或提示已到末页。
        def show(data):
            if load_id is not self.load_id:
                return
            if not data["items"] and offset:
                if delta > 0:
                    self.app.notice("已经是最后一页。")
                else:
                    self.load(-200)
                return
            self.offset = offset
            self.items = data["items"]
            self.number.setText(str(offset//200+1))
            self.filter()
        self.app.request("GET", f"/account/history/task?offset={offset}", callback=show)

    # 根据筛选条件更新可见历史记录。
    def filter(self, *_):
        old = getattr(self, "visible", [])
        index = self.grid.currentRow()
        # 筛选或分组会改变行号，按任务 ID 恢复选中项。
        current = old[index]["id"] if 0 <= index < len(old) else None
        self.visible = []
        rows = []
        items = sorted(self.items, key=lambda r: r.get("session") or r["id"]) if self.group.isChecked() else self.items
        for r in items:
            values = (date_time(r["at"]), (r["session"] or "—")[:8], r["client"], r.get("model", "—"),
                      STATES.get(r["stage"], r["stage"]), hit_summary(r["hits"]), f'{r["elapsed"]} ms')
            if self.search.text().casefold() in (str(values)+str(r["session"])+r["id"]).casefold():
                self.visible.append(r)
                rows.append(values)
        fill_table(self.grid, rows)
        target = next((i for i, item in enumerate(self.visible) if item["id"] == current), -1)
        if target < 0:
            self.grid.setCurrentCell(-1, -1)
            self.select(-1)
        elif self.grid.currentRow() != target:
            self.grid.selectRow(target)

    # 加载选中的任务历史详情。
    def select(self, i, *_):
        self.record = None
        self.detail.clear()
        self.dashboard.live()
        if i < 0 or i >= len(self.visible):
            return
        key = self.visible[i]["id"]
        # 确认选中项仍是原任务后显示详情。
        def show(data):
            if self.grid.currentRow() != i or i >= len(self.visible) or self.visible[i]["id"] != key:
                return
            self.record = data
            self.dashboard.show_record(data)
            stages = data["detail"].get("stages", {})
            parts = [pretty({k: v for k, v in data.items() if k != "detail"})]
            parts.extend(f"━━  {k}  ━━\n{v}" for k, v in stages.items())
            parts.extend(pretty(v) for k, v in data["detail"].items() if k != "stages" and v)
            self.detail.setPlainText("\n\n".join(parts))
        self.app.request("GET", "/account/history/task/"+key, callback=show)

    # 将选中任务详情导出到本地文件。
    def export(self):
        if self.record:
            save_dialog(self.app, "task-"+self.record["id"]+".json", self.record)

    # 删除选中的历史任务记录。
    def delete(self, all_rows=False):
        keys = [self.visible[i.row()]["id"] for i in self.grid.selectionModel().selectedRows()]
        if not all_rows and not keys:
            return
        question = "清空全部推理记录？" if all_rows else f"删除选中的 {len(keys)} 条任务记录？"
        epoch = self.app.epoch
        if QMessageBox.question(self.view, "确认删除", question) != QMessageBox.Yes or epoch != self.app.epoch:
            return

        # 删除完成后恢复实时视图并刷新列表。
        def removed(_):
            self.dashboard.live()
            self.load()
        if all_rows:
            self.app.request("DELETE", "/account/history/task/all", callback=removed)
        else:
            self.app.request("POST", "/account/history/remove", body=keys, callback=removed)


class Workbench:
    # 初始化实时监控、运行日志及历史页面，定时刷新网关状态。
    def __init__(self, app):
        self.app = app
        self.agent = AgentPage(app)
        self.history = HistoryPage(app)
        self.overview = label("", "muted", wrap=True)
        app.overview.view.layout().insertWidget(2, self.overview)
        self.monitor, layout = page("运行监控", "全网关共享并发额度。任务明细和最近 200 条统计仅展示当前账号。")
        self.load = label("", "sectionTitle", wrap=True)
        layout.addWidget(self.load)
        self.performance = label("", "muted", wrap=True)
        layout.addWidget(self.performance)
        self.local = label("", "muted", wrap=True)
        layout.addWidget(self.local)
        self.limits = {k: spin(v) for k, v in MAXIMUM.items()}
        self.apply = button("应用", self.configure)
        row(layout, label("检测"), self.limits["detect"], label("上游"), self.limits["upstream"],
            label("队列"), self.limits["queue"], label("超时 / 秒"), self.limits["timeout"])
        row(layout, label("仅管理员可修改全局额度", "muted"), self.apply)
        self.jobs = table(["请求", "来源", "阶段", "队位", "等待 ms", "检测 ms", "总计 ms", "首 Token ms", "字符/s"])
        layout.addWidget(self.jobs, 2)
        row(layout, button("取消选中任务", self.cancel))
        self.activity = editor(readonly=True)
        layout.addWidget(self.activity)
        self.logs, layout = page("运行日志", "本次启动的最近 500 条可见事件。文件按 1 MiB 轮转，保留 3 份备份，不记录正文或凭据。")
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索模块、请求 ID 或事件")
        self.search.textChanged.connect(self.filter)
        self.module = SelectBox()
        self.module.addItems(["全部模块", "gateway", "scheduler", "account", "routes", "detector", "gate1", "gate2", "gate3"])
        self.module.currentIndexChanged.connect(self.filter)
        self.level = SelectBox()
        self.level.addItems(["全部级别", "INFO", "WARN", "ERROR"])
        self.level.currentIndexChanged.connect(self.filter)
        self.pause = QCheckBox("暂停")
        row(layout, self.search, self.module, self.level, self.pause, button("导出", self.export))
        self.lines = editor(readonly=True, height=350)
        layout.addWidget(self.lines, 1)
        self.views = [("agent", "MiniAgent", self.agent.view), ("monitor", "运行监控", self.monitor),
                      ("history", "任务历史", self.history.view)]
        self.timer = QTimer(app, interval=1000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.gpu = QProcess(app)
        self.gpu.finished.connect(self.gpu_read)
        self.gpu_text = "GPU 暂无数据"
        self.cpu = None
        self.clear()

    # 清理当前工作台的监控状态。
    def clear(self):
        if self.gpu.state() != QProcess.NotRunning:
            self.gpu.kill()
            self.gpu.waitForFinished(1500)
        self.agent.clear()
        self.history.clear()
        self.events = []
        self.filtered = []
        self.active = []
        self.search.clear()
        self.pause.setChecked(False)
        self.module.setCurrentIndex(0)
        self.level.setCurrentIndex(0)
        self.lines.clear()
        self.activity.clear()
        self.overview.clear()
        self.performance.clear()
        self.load.clear()
        self.local.clear()
        fill_table(self.jobs, [])
        self.initial = True
        self.pending = False

    # 进入运行监控页面并刷新数据。
    def enter(self, key):
        if key == "history":
            self.history.enter()
        elif key == "agent":
            self.agent.enter()
        elif key == "monitor":
            self.initial = True
        self.poll()

    # 提交任务调度配置。
    def configure(self):
        self.app.request("PUT", "/account/runtime", body={k: v.value() for k, v in self.limits.items()},
                         callback=lambda _: self.app.notice("已更新全局调度参数。"))

    # 请求取消选中的任务。
    def cancel(self):
        i = self.jobs.currentRow()
        if 0 <= i < len(self.active):
            self.app.request("DELETE", "/account/runtime/"+self.active[i]["id"])

    # 定期获取当前运行任务及资源信息。
    def poll(self):
        if self.pending or not self.app.can_manage or self.app.closing:
            return
        if self.app.current_page == "monitor":
            self.resources()
        self.pending = True
        self.app.request("GET", "/account/runtime", callback=self.update, settled=lambda: setattr(self, "pending", False))

    # 根据网关返回的状态刷新监控界面。
    def update(self, data):
        recent = data["recent"]
        jobs = data["jobs"]
        self.overview.setText(metrics(data))
        self.history.dashboard.update(data)
        # 仅首次刷新填入调度参数，避免定时轮询覆盖管理员正在编辑的值。
        if self.initial:
            for k, box in self.limits.items():
                box.setValue(data["limits"][k])
                box.setEnabled(bool(self.app.identity.get("is_admin")))
            self.apply.setEnabled(bool(self.app.identity.get("is_admin")))
            self.initial = False
        self.load.setText(metrics(data))
        # 平均耗时和 P95 使用最近的任务样本，请求数单独统计近一分钟。
        ms = sorted(r["elapsed"] for r in recent)
        rpm = sum(r["at"] >= time()-60 for r in recent)
        self.performance.setText(f'近一分钟 {rpm} 个请求     平均 {sum(ms)//max(1,len(ms))} ms     '
                                 f'P95 {ms[ceil(.95*len(ms))-1] if ms else 0} ms     完成 {len(ms)} 项（含失败）')
        latest = (jobs or recent or [{}])[0]
        if info := latest.get("adaptive"):
            self.performance.setText(self.performance.text() + "\n" + adaptive_summary(info))
        i = self.jobs.currentRow()
        selected = self.active[i]["id"] if 0 <= i < len(self.active) else None
        self.active = jobs
        fill_table(self.jobs, [(r["id"][:10], r["client"], STATES.get(r["stage"], r["stage"]), r["position"] or "—",
                                sum(v for k,v in r["times"].items() if k.startswith("wait_")),
                                r["times"].get("detect", 0), r["elapsed"], r.get("ttft", "—"), r.get("cps", "—"))
                               for r in jobs])
        for i, r in enumerate(jobs):
            if r["id"] == selected:
                self.jobs.selectRow(i)
        if not self.pause.isChecked() and self.events != data["events"]:
            self.events = data["events"]
            self.filter()
        self.activity.setPlainText("\n".join(self.format(e) for e in reversed(data["events"][-30:])))

    # 将单条运行日志格式化为带时间、等级和模块的文本。
    @staticmethod
    def format(e):
        return f'{date_time(e["at"])}   {e["level"]:<6}  {e["module"]:<12}  {e["id"]}   {STATES.get(e["event"],e["event"])}'

    # 根据条件筛选运行日志。
    def filter(self, *_):
        self.filtered = [e for e in self.events if (not self.level.currentIndex() or e["level"] == self.level.currentText())
                         and (not self.module.currentIndex() or e["module"] == self.module.currentText())
                         and self.search.text().lower() in (self.format(e)+e["event"]).lower()]
        self.lines.setPlainText("\n".join(map(self.format, self.filtered)))
        self.lines.verticalScrollBar().setValue(self.lines.verticalScrollBar().maximum())

    # 导出当前监控数据。
    def export(self):
        save_dialog(self.app, "runtime.json", self.filtered)

    # 读取本地 GPU 资源信息。
    def gpu_read(self, *_):
        text = bytes(self.gpu.readAllStandardOutput()).decode(errors="replace").strip()
        if text:
            self.gpu_text = "GPU % · 已用 / 总显存 MiB   "+text

    # 更新系统资源监控的展示。
    def resources(self):
        if self.gpu.state() == QProcess.NotRunning:
            self.gpu.start("nvidia-smi", ["--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"])
        try:
            stats = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
            total, idle = sum(stats), stats[3]+stats[4]
            usage = "—" if not self.cpu else f"{100*(1-(idle-self.cpu[1])/max(1,total-self.cpu[0])):.0f}%"
            self.cpu = total, idle
            mem = {l.split()[0]: int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines()}
            self.local.setText(f'CPU {usage}    内存 {100*(1-mem["MemAvailable:"]/mem["MemTotal:"]):.0f}%    '+self.gpu_text)
        except (OSError, ValueError, KeyError, IndexError):
            self.local.setText(self.gpu_text)
