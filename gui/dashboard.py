"""Presentation view driven by real job telemetry and explicitly opened history."""
from collections import Counter
import json
import re
from time import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from .widgets import ACTIONS, row, button, editor, label, page

NODES = ["客户端", "规则", "实体", "语义", "上游", "回填"]
FIELDS = ["received", "gate1", "gate2", "gate3", "upstream_reply", "returned"]


# 将自适应检测指标转换为简洁展示文本。
def adaptive_summary(info):
    level = f"L{info['user']}" if info["user"] else "—"
    reason = ACTIONS.get(info["reason"], info["reason"])
    return (f"目标 L{info['target']}    最新用户输入 {level}    复用 {info['reused']} 个字段"
            f"    其余仅 L1 {info['history_l1']} 个字段    {reason}")


class Highlights(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.originals = []
        self.marker = re.compile(r"\[PG_[0-9a-f]{12}_\d+\]")
        self.hidden, self.original = QTextCharFormat(), QTextCharFormat()
        self.hidden.setBackground(QColor("#b6f2dd"))
        self.original.setBackground(QColor("#ffdbba"))
        for style in (self.hidden, self.original):
            style.setForeground(QColor("#101b33"))

    # 对当前文本块应用语法高亮。
    def highlightBlock(self, text):
        # QTextDocument indexes UTF-16 code units, including surrogate pairs.
        def mark(start, end, style):
            offset = len(text[:start].encode("utf-16-le")) // 2
            size = len(text[start:end].encode("utf-16-le")) // 2
            self.setFormat(offset, size, style)

        for value in self.originals:
            start = text.find(value)
            if start >= 0:
                mark(start, start+len(value), self.original)
        for match in self.marker.finditer(text):
            mark(*match.span(), self.hidden)


class Charts(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(550, 235)
        self.data = []

    # 将任务性能数据绘制为图表。
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#111b35"))
        p.drawRoundedRect(self.rect(), 15, 15)
        font = p.font()
        font.setPixelSize(max(13, min(19, w//70)))
        p.setFont(font)

        def text(x, y, value, color="#c7d4f5"):
            p.setPen(QColor(color))
            p.drawText(int(x), int(y), str(value))

        def bar(x, y, width, height, color):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(x, y, max(1, width), height), 3, 3)

        data = self.data
        if not data:
            text(24, 38, "等待首条任务 · 从 MiniAgent 或其他客户端发起请求")
            return
        counts, duration = Counter(), Counter()
        now = int(time()/60)
        for r in data:
            slot = now-r["at"]//60
            counts[slot] += 1
            duration[slot] += r["times"].get("detect", 0)
        peak = max(1, *(counts[i] for i in range(15)))
        averages = [duration[i]/max(1,counts[i]) for i in range(14,-1,-1)]
        text(18, 25, "近 15 分钟     请求量", "#6ae2da")
        text(max(186, w*.20), 25, "平均检测 ms", "#c0a8ff")
        unit = (w*.48-26)/15
        baseline = h-47
        for i, avg in enumerate(averages):
            x = 19+i*unit
            size = counts[14-i]/peak*(baseline-56)
            bar(x, baseline-size, unit*.42, size, "#47d6c6")
            size = avg/max(1,max(averages))*(baseline-56)
            bar(x+unit*.45, baseline-size, unit*.32, size, "#ab92fa")
        text(18, h-18, f"峰值 {peak} 次 / 分钟     最高均值 {max(averages):.0f} ms")
        gates, kinds, sources, actions = Counter(), Counter(), Counter(), Counter()
        for r in data:
            gates.update(r["hits"])
            kinds.update(r.get("entities", {}))
            sources[r["client"]] += 1
            action = r["stage"]
            name = "阻断" if action in ("privacy_blocked", "unsafe_content") else (
                ("脱敏" if sum(r["hits"].values()) else "放行") if action.startswith("completed") else "其他")
            actions[name] += 1
        x = w*.51
        text(x, 25, f"各层命中 · 最近 {len(data)} 项")
        for i, color in enumerate(("#53dbcb", "#ac97ff", "#f5b776")):
            n = gates[f"gate{i+1}"]
            y = 25 + (h-46)*(i+1)/7
            text(x, y, f"G{i+1}")
            bar(x+32, y-10, (w*.48-94)*n/max(1,sum(gates.values())), 10, color)
            text(w-54, y, n)
        for i, (title, values) in enumerate([("处理", actions), ("来源", sources), ("类型", kinds)]):
            summary = "   ".join(f"{k} {n}" for k,n in values.most_common(4)) or "暂无"
            line = p.fontMetrics().elidedText(summary, Qt.ElideRight, int(w-x-68))
            y = 25 + (h-46)*(i+5)/7
            text(x, y, title, "#80a1d4")
            text(x+44, y, line)
        p.end()


class Dashboard:
    def __init__(self, app):
        self.view, layout = page("隐私可视化", "实时数据来自当前账号。历史回放仅展示已记录的内容，不会重新发起推理。")
        self.panel = QWidget()
        layout.addWidget(self.panel, 1)
        box = QVBoxLayout(self.panel)
        self.screen = QDialog(app)
        self.screen.setWindowTitle("PrivacyGate · 演示")
        self.screen.setStyleSheet("QDialog {background:#091327} QLabel {color:#c4dafa} QPlainTextEdit {background:#111b35;color:#dce8ff}")
        QVBoxLayout(self.screen)
        self.screen.finished.connect(lambda *_: layout.addWidget(self.panel, 1))
        self.head = label("", "sectionTitle", wrap=True)
        box.addWidget(self.head)
        self.chart = Charts()
        box.addWidget(self.chart, 2)
        self.nodes = [button(name, lambda _, i=i: self.select(i)) for i,name in enumerate(NODES)]
        row(box, *self.nodes)
        self.details = editor(readonly=True, height=115)
        self.highlight = Highlights(self.details.document())
        box.addWidget(self.details, 1)
        self.play = button("播放", self.toggle)
        row(box, button("跟随实时", self.live), self.play, button("下一步", self.step), button("切换全屏", self.full))
        self.timer = QTimer(self.panel, interval=1350)
        self.timer.timeout.connect(self.step)
        self.clear()

    # 切换仪表盘的嵌入式和全屏显示状态。
    def full(self):
        if self.screen.isVisible():
            self.screen.close()
        else:
            self.screen.layout().addWidget(self.panel)
            self.panel.show()
            self.screen.showFullScreen()

    # 清理仪表盘中的任务数据。
    def clear(self):
        self.screen.close()
        self.chart.data = []
        self.chart.update()
        self.latest = {}
        self.load = ""
        self.live()

    # 切换到实时任务监控视图。
    def live(self):
        self.timer.stop()
        self.play.setText("播放")
        self.follow = True
        self.record = self.latest
        self.draw()

    # 加载已保存的任务历史进行回放。
    def replay(self, record):
        self.record = record
        self.select(0)
        self.toggle()

    # 选择需要展示的任务。
    def select(self, i):
        self.follow = False
        self.timer.stop()
        self.play.setText("播放")
        self.index = i
        self.draw()

    # 推进历史任务的回放进度。
    def step(self):
        if self.index == 5:
            self.select(0)
            return
        self.follow = False
        self.index += 1
        if self.index == 5:
            self.select(5)
        self.draw()

    # 切换回放运行状态。
    def toggle(self):
        if self.timer.isActive():
            self.select(self.index)
        elif self.record:
            self.follow = False
            if self.index == 5:
                self.index = 0
            self.timer.start()
            self.play.setText("暂停")
            self.draw()

    # 更新仪表盘的实时数据。
    def update(self, data):
        self.chart.data = data["recent"]
        self.chart.update()
        rows = data["jobs"] or data["recent"]
        self.latest = rows[0] if rows else {}
        self.load = f'排队 {data["waiting"]}   检测 {data["busy"].get("detect",0)}   上游 {data["busy"].get("upstream",0)}'
        if self.follow:
            self.record = self.latest
            self.draw()

    # 根据当前任务数据刷新界面展示。
    def draw(self):
        r = self.record
        stage = r.get("stage", "")
        if self.follow:
            self.index = {"wait_detect":0, "detect":1, "review":3, "upstream":4,
                          "wait_upstream":4}.get(stage, 5 if r else 0)
            if stage == "detect":
                current = r.get("gate")
                if current in FIELDS:
                    self.index = FIELDS.index(current)
        mode = "实时" if self.follow else "回放"
        self.head.setText(f'{mode}   ·   {r.get("client","等待请求")}   {r.get("id","")[:10]}    {self.load}')
        for i, node in enumerate(self.nodes):
            k = FIELDS[i]
            suffix = f' {r.get("hits",{}).get(k,0)}' if 1 <= i <= 3 else ""
            node.setText(NODES[i]+suffix)
            node.setStyleSheet("background:#13786e;color:white;border-radius:9px" if i==self.index else "")
        if not r:
            self.highlight.originals = []
            self.details.clear()
            return
        k = FIELDS[self.index]
        details = r.get("detail", {})
        stages = details.get("stages", {})
        self.highlight.originals = [item["value"] for item in details.get("findings", [])
                                    if item.get("value") and item["gate"] in ("gate1", "gate2")]
        text = stages.get(k, "")
        if k.startswith("gate"):
            findings = [x for x in details.get("findings", []) if x["gate"] == k]
            text = f'{r["hits"].get(k,0)} 项命中   ·   {r["gates"].get(k,"—")} ms\n'
            if findings:
                text += json.dumps(findings, ensure_ascii=False, indent=2)
            if k == "gate3" and "forwarded" in stages:
                text += "\n外发内容\n"+stages["forwarded"]
        summary = f'{ACTIONS.get(stage,stage)}    {r["elapsed"]} ms    首 Token {r.get("ttft","—")} ms    {r.get("tps","—")} tok/s'
        if info := r.get("adaptive"):
            summary += "\n" + adaptive_summary(info)
        if self.highlight.originals:
            summary += "    橙色 · 命中原文    绿色 · 占位符"
        self.details.setPlainText(summary+"\n"+(text or "此视图无正文。可在任务历史选择已保存详情的记录回放。"))
