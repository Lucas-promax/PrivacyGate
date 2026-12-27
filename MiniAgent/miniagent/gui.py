"""Standalone MiniAgent desktop, also embeddable as a Qt widget."""
import json
import re
from pathlib import Path
from time import monotonic
import sys

from PySide6.QtCore import QProcess, Qt, QTimer, Signal, QSize
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
    QScrollArea, QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from .agent_widgets import Composer, ToolDetails, Transcript
from .choice import ChoiceBox
from .config import DATA_ROOT, INSTALL_ROOT, is_loopback, load_settings
from .model_dialog import ModelDialog
from .input_method import configure_input_method
from .pinyin_input import PinyinInput
from .sessions import SessionStore

COMMANDS = {
    "/model": "选择模型", "/new": "在当前项目新建对话", "/sessions": "查找对话",
    "/session": "按 ID 打开对话", "/pwd": "显示项目路径", "/help": "查看命令", "/exit": "退出工作区",
}


# 创建带指定文字及样式的标签控件。
def label(text, name=""):
    item = QLabel(text)
    item.setTextFormat(Qt.PlainText)
    item.setObjectName(name)
    return item


# 创建用于界面操作的按钮。
def button(text, action, name="quiet"):
    item = QPushButton(text)
    item.setObjectName(name)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(lambda _=False: action())
    return item


# 创建单行输入控件。
def line(layout, *items):
    bar = QHBoxLayout()
    bar.setSpacing(6)
    for item in items:
        if item is None:
            bar.addStretch()
        else:
            bar.addWidget(item)
    layout.addLayout(bar)
    return bar


# 生成桌面界面的 Qt 样式表。
def style(dark, scale=1):
    if dark:
        bg, side, fg, muted, stroke, hover, active = (
            "#202123", "#18191b", "#f2f2f2", "#afb0b6", "#404147", "#2d2f33", "#36383d")
    else:
        bg, side, fg, muted, stroke, hover, active = (
            "#ffffff", "#f7f7f8", "#202124", "#696b73", "#e1e2e5", "#eeeef0", "#e7e7ea")
    rules = f"""
        QWidget#mini, QWidget#mini QWidget {{ color:{fg}; font-size:14px; }}
        QWidget#mini, #mini #messages, #mini QScrollArea, #mini QTextBrowser, #mini QPlainTextEdit,
        #mini #compose, #mini QComboBox, #mini #suggestions {{background:{bg};}}
        QListView#choiceList {{background:{bg}; color:{fg}; border:1px solid {stroke};}}
        QListView#choiceList::item {{padding:8px 12px;}}
        QListView#choiceList::item:selected {{background:{active}; color:{fg};}}
        QListView#choiceList::item:hover {{background:{hover}; color:{fg};}}
        #mini #projects, #mini #threads, #mini #search {{background:{side};}}
        #mini #projects {{border-right:1px solid {stroke};}}
        #mini QPushButton, #mini QComboBox, #mini QLineEdit, #mini QListWidget,
        #mini QTextBrowser, #mini QPlainTextEdit {{border:none; padding:0;}}
        #mini QPushButton, #mini QComboBox {{background:transparent; padding:5px 9px; min-height:21px;
            border-radius:8px; font-weight:500;}}
        #mini QPushButton:hover, #mini QComboBox:hover, #mini QListWidget::item:hover {{background:{hover};}}
        #mini #quiet, #mini #hint, #mini #toolCall, #mini #search {{color:{muted}; font-size:13px;}}
        #mini #toolCall, #mini #navItem {{text-align:left;}}
        #mini #threads::item, #mini #suggestions::item {{border-radius:8px; padding:4px 8px;}}
        #mini QListWidget::item:selected {{color:{fg}; background:{active};}}
        #mini #search {{border:1px solid {stroke}; padding:6px 9px; border-radius:8px;}}
        #mini #headline {{font-size:28px; font-weight:600;}}
        #mini #title {{font-size:15px; font-weight:600;}}
        #mini #compose, #mini #suggestions {{border:1px solid {stroke}; border-radius:18px;}}
        #mini #question {{background:{hover}; border-radius:15px;}}
        #mini #toolDetails {{background:{side}; border:1px solid {stroke}; border-radius:10px;}}
        #mini #toolContent {{background:transparent; padding:0; font-family:monospace; font-size:13px;}}
        #mini #toolCall:checked {{color:{fg}; background:{hover};}}
        #mini #codeBlock {{background:{side}; border-radius:10px;}}
        #mini #codeText {{background:transparent; font-family:monospace;}}
        #mini #userMessage {{background:transparent;}}
        #mini #answer, #mini #userMessage, #mini #prompt {{font-size:16px; padding:0;}}
        #mini #submit {{background:{fg}; color:{bg}; border-radius:15px; padding:0; font-size:21px;}}
        #mini #submit:disabled {{background:{stroke};}}
        #mini #top {{border-bottom:1px solid {stroke};}}
        #mini QDialog, #mini QMenu, #mini QComboBox QAbstractItemView {{background:{bg}; color:{fg};}}
        #mini QDialog QLineEdit, #mini QDialog QPlainTextEdit, #mini QDialog QComboBox {{
            border:1px solid {stroke}; border-radius:6px; padding:5px; background:{bg}; }}
    """
    return re.sub(r"font-size:(\d+)px", lambda m: f"font-size:{round(int(m[1])*scale)}px", rules)


class MiniAgent(QWidget):
    back = Signal()
    popout = Signal()
    connect_provider = Signal()

    # 创建 MiniAgent 桌面界面，连接会话管理、输入法和任务进度事件。
    def __init__(self, *, embedded=False, store=None):
        super().__init__()
        self.setWindowTitle("MiniAgent")
        self.setObjectName("mini")
        self.setAttribute(Qt.WA_StyledBackground)
        self.scale = 1
        self.embedded = embedded
        self.store = store
        self.sessions = {}
        self.drafts = {}
        self.collapsed = set()
        self.progress = QTimer(self, interval=500)
        self.progress.timeout.connect(self.update_progress)
        self.approved = set()
        self.process = self.approval = self.key = None
        self.settings = {"default_model": "", "models": {}}
        self.dark = False
        self.setStyleSheet(style(False))
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("projects")
        self.sidebar.setFixedWidth(254)
        root.addWidget(self.sidebar)
        left = QVBoxLayout(self.sidebar)
        left.setContentsMargins(13, 16, 13, 14)
        left.setSpacing(8)
        if embedded:
            left.addWidget(button("←   PrivacyGate", self.back.emit, "navItem"))
        else:
            left.addWidget(label("  MiniAgent", "title"))
        left.addSpacing(10)
        left.addWidget(button("＋   新对话", self.new, "navItem"))
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("搜索对话     Ctrl K")
        self.search.textChanged.connect(self.rebuild)
        self.search.returnPressed.connect(self.first_result)
        left.addWidget(self.search)
        left.addSpacing(9)
        line(left, label("  项目", "hint"), None, button("＋ 添加项目", self.pick))
        self.threads = QListWidget()
        self.threads.setObjectName("threads")
        self.threads.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.threads.itemClicked.connect(self.open_item)
        self.threads.setContextMenuPolicy(Qt.CustomContextMenu)
        self.threads.customContextMenuRequested.connect(self.context_menu)
        left.addWidget(self.threads, 1)
        self.remove_chat = button("删除当前对话", self.delete)
        self.remove_chat.setToolTip("仅从列表隐藏，保留本机记录和工作区文件")
        self.hidden_chats = button("已隐藏", self.restore_chat)
        self.hidden_chats.setToolTip("查看并恢复隐藏的对话")
        line(left, self.remove_chat, None, self.hidden_chats)
        if embedded:
            left.addWidget(button("连接 PrivacyGate…", self.connect_provider.emit, "navItem"))
        line(left, button("模型设置", self.configure, "navItem"), None, button("切换主题", self.theme))

        main = QVBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        root.addLayout(main, 1)
        top = QFrame()
        top.setObjectName("top")
        main.addWidget(top)
        bar = QVBoxLayout(top)
        self.title = label("新对话", "title")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.project = label("", "hint")
        toggle = button("◧", self.toggle_sidebar)
        toggle.setToolTip("切换侧栏")
        self.more = button("•••", self.menu)
        self.pop = button("独立窗口 ↗", self.popout.emit)
        self.pop.setVisible(embedded)
        header = line(bar, toggle, self.project, self.title, self.more, self.pop)
        header.setStretch(2, 1)
        center = QHBoxLayout()
        main.addLayout(center, 1)
        center.addStretch()
        frame = QWidget()
        self.center = frame
        center.addWidget(frame, 100)
        center.addStretch()
        body = QVBoxLayout(frame)
        body.setContentsMargins(24, 0, 24, 18)
        body.setSpacing(8)
        self.stack = QStackedWidget()
        self.welcome = QWidget()
        empty = QVBoxLayout(self.welcome)
        empty.addStretch()
        self.head = label("今天想做什么？", "headline")
        empty.addWidget(self.head, 0, Qt.AlignHCenter)
        self.hint = button("＋  选择项目文件夹", self.pick)
        empty.addWidget(self.hint, 0, Qt.AlignHCenter)
        empty.addSpacing(20)
        self.stack.addWidget(self.welcome)
        self.chat = Transcript()
        self.stack.addWidget(self.chat)
        body.addWidget(self.stack, 1)
        self.status = label("", "hint")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        body.addWidget(self.status)
        self.commands = QListWidget()
        self.commands.setObjectName("suggestions")
        self.commands.itemClicked.connect(lambda _: self.choose_command())
        self.commands.hide()
        body.addWidget(self.commands)
        compose = QFrame()
        compose.setObjectName("compose")
        box = QVBoxLayout(compose)
        box.setContentsMargins(15, 13, 12, 10)
        self.text = Composer()
        self.text.submit.connect(self.start)
        self.text.complete.connect(self.choose_command)
        self.text.textChanged.connect(self.suggest)
        self.text.dismiss.connect(self.dismiss)
        self.text.browse.connect(self.browse)
        box.addWidget(self.text)
        self.model = ChoiceBox()
        self.model.setSizeAdjustPolicy(ChoiceBox.AdjustToContents)
        self.model.setMaximumWidth(300)
        self.model.setMinimumWidth(114)
        self.model.activated.connect(self.select_model)
        self.permission = ChoiceBox()
        self.permission.addItems(["修改前确认", "本会话自动批准"])
        self.permission.activated.connect(self.permissions)
        self.send = button("↑", self.start, "submit")
        self.send.setFixedSize(34, 34)
        self.send.setToolTip("Enter 发送，Shift+Enter 换行")
        line(box, button("＋", self.configure), self.model, self.permission, None, self.send)
        body.addWidget(compose)
        self.foot = label("", "hint")
        self.foot.setWordWrap(True)
        body.addWidget(self.foot)
        self.bottom = QWidget()
        body.addWidget(self.bottom, 1)
        for sequence, action in [("Ctrl+N", self.new), ("Ctrl+K", self.find), ("Ctrl+B", self.toggle_sidebar)]:
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)

    # 应用当前界面主题。
    def theme(self):
        self.dark = not self.dark
        self.setStyleSheet(style(self.dark, self.scale))

    # 窗口大小变化后更新布局。
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adapt()

    # 根据窗口尺寸调整界面布局。
    def adapt(self):
        width = self.width()
        scale = 1.25 if width >= 2200 else 1.125 if width >= 1600 else 1
        if scale != self.scale:
            self.scale = scale
            self.setStyleSheet(style(self.dark, scale))
            self.sidebar.setFixedWidth(round(254*scale))
            self.model.setMaximumWidth(round(300*scale))
            self.text.fit()
            self.rebuild()
        available = width - (0 if self.sidebar.isHidden() else self.sidebar.width())
        self.center.setMaximumWidth(max(880, min(2100, round(available*.83))))
        self.chat.reflow()

    # 切换会话侧栏的显示状态。
    def toggle_sidebar(self):
        self.sidebar.setVisible(self.sidebar.isHidden())
        self.adapt()

    # 根据搜索内容筛选会话。
    def find(self):
        self.sidebar.show()
        self.adapt()
        self.search.setFocus()
        self.search.selectAll()

    # 进入指定界面状态。
    def enter(self):
        if self.process:
            return
        self.store = self.store or SessionStore()
        self.reload_models()
        self.refresh()
        self.switch(self.key if self.key in self.sessions else next(iter(self.sessions), None))

    # 重新加载本地模型配置。
    def reload_models(self):
        try:
            self.settings = load_settings()
        except (ValueError, OSError) as exc:
            self.settings = {"default_model": "", "models": {}}
            if (DATA_ROOT/"settings.json").exists():
                self.status.setText(f"请检查 settings.json，配置读取失败。{exc}")
                return False
        return True

    # 刷新会话列表及相关界面状态。
    def refresh(self):
        self.sessions = {s["id"]: s for s in self.store.list()}
        self.rebuild()

    # 打开搜索结果中的第一个会话。
    def first_result(self):
        for index in range(self.threads.count()):
            key = self.threads.item(index).data(Qt.UserRole)
            if key in self.sessions:
                self.switch(key)
                return

    # 重新构建会话列表。
    def rebuild(self, *_):
        self.threads.clear()
        needle = self.search.text().strip().casefold()
        groups = {}
        for s in self.sessions.values():
            if needle and needle not in (s["workspace"]+s["title"]+s["id"]).casefold() and not any(
                    needle in (m.get("content") or "").casefold() for m in s["messages"]):
                continue
            groups.setdefault(s["workspace"], []).append(s)
        for path, sessions in groups.items():
            closed = not needle and path in self.collapsed
            project = QListWidgetItem()
            project.setFlags(Qt.ItemIsEnabled)
            project.setSizeHint(QSize(190, round(37*self.scale)))
            self.threads.addItem(project)
            holder = QWidget()
            buttons = QHBoxLayout(holder)
            buttons.setContentsMargins(0, 0, 0, 0)
            folder = button(("›  " if closed else "⌄  ")+(Path(path).name or path)[:17],
                            lambda p=path: self.fold(p), "navItem")
            folder.setToolTip(path)
            folder.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            buttons.addWidget(folder, 1)
            add = button("＋", lambda p=path: self.create(p))
            add.setToolTip("在此项目新建对话")
            buttons.addWidget(add)
            self.threads.setItemWidget(project, holder)
            if closed:
                continue
            for s in sessions:
                item = QListWidgetItem("    "+s["title"])
                item.setData(Qt.UserRole, s["id"])
                item.setToolTip(s["title"]+" · "+s["id"])
                item.setSizeHint(QSize(200, round(28*self.scale)))
                self.threads.addItem(item)
                if self.key == s["id"]:
                    self.threads.setCurrentItem(item)

    # 切换会话分组展开状态。
    def fold(self, path):
        self.collapsed.symmetric_difference_update({path})
        self.rebuild()

    # 打开列表中指定会话项。
    def open_item(self, item):
        key = item.data(Qt.UserRole)
        if key in self.sessions:
            self.switch(key)

    # 选择会话工作区。
    def pick(self):
        if self.process:
            return
        path = QFileDialog.getExistingDirectory(self, "选择 MiniAgent 工作区")
        if path:
            self.create(path)

    # 启动新会话创建流程。
    def new(self):
        if self.process:
            return
        if self.key:
            self.create(self.sessions[self.key]["workspace"])
        else:
            self.pick()

    # 根据当前配置创建新会话。
    def create(self, path):
        if self.process:
            return
        self.collapsed.discard(path)
        self.search.clear()
        self.drafts[self.key] = self.text.toPlainText()
        model = self.model.currentData() or self.settings["default_model"]
        self.key = self.store.create(path, model)["id"]
        self.refresh()
        self.switch(self.key, remember=False)

    # 切换会话前暂存输入草稿，再恢复目标会话的工作区、模型和授权状态。
    # 刷新侧栏和消息记录，最后将焦点移回输入框。
    def switch(self, key, remember=True):
        if self.process:
            return
        if remember:
            self.drafts[self.key] = self.text.toPlainText()
        self.key = key
        self.remove_chat.setEnabled(bool(key))
        session = self.sessions.get(key, {})
        path = session.get("workspace", "")
        self.title.setText(session.get("title", "新对话"))
        self.project.setText((Path(path).name[:24]+"   /") if path else "MiniAgent")
        self.project.setToolTip(path)
        self.permission.setCurrentIndex(int(key in self.approved))
        self.permission.setEnabled(bool(key))
        self.status.clear()
        self.text.setPlainText(self.drafts.get(key, session.get("draft", "")))
        self.text.moveCursor(self.text.textCursor().MoveOperation.End)
        self.models(session.get("model", self.settings["default_model"]))
        self.rebuild()
        self.render()
        self.text.setFocus()

    # 保存当前会话状态。
    def save(self):
        session = self.sessions[self.key]
        self.store.save(session)
        self.title.setText(session["title"])
        self.refresh()

    # 根据本地模型配置刷新下拉列表，并选中当前模型。
    def models(self, current):
        self.model.clear()
        for name, config in self.settings["models"].items():
            self.model.addItem(name, name)
            self.model.setItemData(self.model.count()-1, config["model"]+" · "+config["base_url"], Qt.ToolTipRole)
        if current and self.model.findData(current) < 0:
            self.model.addItem(current+"（已移除）", current)
        self.model.addItem("＋ 配置模型…", "")
        self.model.setCurrentIndex(max(0, self.model.findData(current)))
        config = self.settings["models"].get(current)
        if config:
            destination = "本机服务" if is_loopback(config) else "直连外部服务"
            self.foot.setText(f'{destination}   ·   {config["model"]}   ·   {config["base_url"]}')
        else:
            self.foot.setText("请选择可用的模型配置")
        self.model.setToolTip(self.foot.text())

    # 切换当前会话使用的模型。
    def select_model(self, index):
        name = self.model.itemData(index)
        if not name:
            self.configure()
            return
        self.choose(name)

    # 根据模型名称更新当前会话的模型选择。
    def choose(self, name):
        if name not in self.settings["models"]:
            self.status.setText("模型不存在，请使用 /model 查看可用模型。")
            return
        if self.key:
            self.sessions[self.key]["model"] = name
            self.save()
        self.models(name)
        self.text.setFocus()

    # 打开模型配置对话框。
    def configure(self):
        if self.process:
            return
        if not self.reload_models():
            return
        current = self.sessions.get(self.key, {}).get("model", self.settings["default_model"])
        dialog = ModelDialog(self, self.settings, current)
        if dialog.exec():
            self.reload_models()
            if dialog.selected:
                self.choose(dialog.selected)
                return
        self.models(current)

    # 根据用户确认结果更新当前会话的自动批准状态。
    def permissions(self, index):
        if index and QMessageBox.question(self, "自动批准", "允许本会话自动执行工作区写入、覆盖和删除？") == QMessageBox.Yes:
            self.approved.add(self.key)
        else:
            self.approved.discard(self.key)
            self.permission.setCurrentIndex(0)
        self.text.setFocus()

    # 展示会话项的操作菜单。
    def context_menu(self, point):
        item = self.threads.itemAt(point)
        if item and item.data(Qt.UserRole) in self.sessions:
            self.menu(item.data(Qt.UserRole), self.threads.viewport().mapToGlobal(point))

    # 显示指定会话的重命名和隐藏操作。
    def menu(self, key=None, position=None):
        key = key or self.key
        if self.process or not key:
            return
        menu = QMenu(self)
        rename = menu.addAction("重命名")
        remove = menu.addAction("删除对话（仅隐藏）")
        action = menu.exec(position or self.more.mapToGlobal(self.more.rect().bottomLeft()))
        if action == remove:
            self.delete(key)
        elif action == rename:
            self.switch(key)
            self.rename()
        menu.deleteLater()

    # 更新选中会话的名称。
    def rename(self):
        name, ok = QInputDialog.getText(self, "重命名对话", "标题", text=self.title.text())
        if ok and name.strip():
            self.sessions[self.key]["title"] = name.strip()[:80]
            self.save()

    # 隐藏会话并撤销本地自动批准状态，必要时切换到其他会话。
    def delete(self, key=None):
        key = key or self.key
        if self.process or key not in self.sessions:
            return
        try:
            self.store.delete(key)
        except OSError as exc:
            self.status.setText(f"隐藏对话失败：{exc}")
            return
        self.approved.discard(key)
        self.refresh()
        if self.key not in self.sessions:
            self.switch(next(iter(self.sessions), None))
        self.status.setText("对话已隐藏，可在侧栏「已隐藏」中恢复。")

    # 从隐藏列表中选择会话，恢复并打开对应工作区。
    def restore_chat(self):
        if self.process or not self.store:
            return
        try:
            hidden = self.store.list(hidden=True)
            if not hidden:
                self.status.setText("暂无隐藏的对话。")
                return
            choices = {f'{s["title"][:40]} · {Path(s["workspace"]).name} · {s["id"]}': s for s in hidden}
            choice, ok = QInputDialog.getItem(self, "已隐藏的对话", "选择要恢复的对话", list(choices), 0, False)
            if not ok:
                return
            session = choices[choice]
            self.store.restore(session["id"])
        except (OSError, ValueError) as exc:
            self.status.setText(f"恢复对话失败：{exc}")
            return
        self.search.clear()
        self.collapsed.discard(session["workspace"])
        self.refresh()
        self.switch(session["id"])

    # 按消息顺序重绘对话，用工具调用 ID 将执行结果放回对应的详情卡片。
    def render(self):
        self.chat.clear()
        session = self.sessions.get(self.key, {})
        messages = session.get("messages", [])
        self.empty(not messages)
        results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
        for m in messages:
            if m["role"] == "tool":
                continue
            self.chat.message(m.get("content"), m["role"] == "user")
            for call in m.get("tool_calls") or []:
                fn = call["function"]
                self.chat.tool(fn["name"], fn["arguments"], results.get(call["id"], ""))
        self.status.setText(session.get("notice", ""))

    # 显示无对话时的初始页面。
    def empty(self, empty):
        self.stack.setCurrentWidget(self.welcome if empty else self.chat)
        self.bottom.setVisible(empty)
        self.hint.setText(("⌄  "+self.project.text().rstrip(" /")) if self.key else "＋  选择项目文件夹")
        self.hint.setToolTip(self.project.toolTip())

    # 根据当前输入提供操作建议。
    def suggest(self):
        value = self.text.toPlainText()
        self.commands.clear()
        if value.startswith("/") and " " not in value:
            for cmd, detail in COMMANDS.items():
                if cmd.startswith(value):
                    self.commands.addItem(cmd+"     "+detail)
        count = self.commands.count()
        self.text.suggesting = bool(count)
        self.commands.setVisible(bool(count))
        self.commands.setFixedHeight(min(count, 4)*round(36*self.scale)+15)
        self.commands.setCurrentRow(0)

    # 根据方向切换命令提示列表中的选中项。
    def browse(self, direction):
        self.commands.setCurrentRow((self.commands.currentRow()+direction)%self.commands.count())

    # 隐藏当前输入提示面板。
    def dismiss(self):
        if self.text.suggesting:
            self.commands.hide()
            self.text.suggesting = False
        elif self.process:
            self.stop()

    # 执行命令提示列表中当前选中的命令。
    def choose_command(self):
        current = self.commands.currentItem()
        if current is not None:
            self.command(current.text().split()[0])

    # 解析并执行界面支持的斜杠命令。
    def command(self, value):
        self.text.clear()
        cmd, _, arg = value.partition(" ")
        arg = arg.strip()
        if cmd == "/model":
            self.reload_models()
            if arg:
                self.choose(arg)
            else:
                self.models(self.model.currentData())
                self.model.showPopup()
        elif cmd == "/new":
            self.new()
        elif cmd == "/pwd":
            self.status.setText(self.project.toolTip() or "尚未选择项目")
        elif cmd == "/session" and arg in self.sessions:
            self.switch(arg)
        elif cmd in ("/sessions", "/session"):
            self.find()
        elif cmd in ("/exit", "/quit"):
            self.back.emit() if self.embedded else self.close()
        else:
            self.status.setText("   ".join(k+" "+v for k,v in COMMANDS.items()) if cmd == "/help" else "未知命令，输入 /help 查看命令。")

    # 更新执行期间的控件状态。
    def busy(self, running):
        self.send.setText("■" if running else "↑")
        self.send.setToolTip("停止生成" if running else "Enter 发送，Shift+Enter 换行")
        for widget in (self.threads, self.model, self.permission, self.more):
            widget.setEnabled(not running)
        self.remove_chat.setEnabled(not running and bool(self.key))
        self.hidden_chats.setEnabled(not running)
        self.text.setReadOnly(running)
        self.search.setEnabled(not running)

    # 先处理斜杠命令，再校验当前会话、模型和工作区。
    # 普通消息先保存为草稿，随后启动独立进程执行本轮对话。
    def start(self):
        if self.process:
            self.stop()
            return
        text = self.text.toPlainText().strip()
        if not text:
            return
        if text.startswith("/"):
            if self.text.suggesting:
                self.choose_command()
            else:
                self.command(text)
            return
        if not self.key:
            self.pick()
            if not self.key:
                return
            self.text.setPlainText(text)
            self.drafts.pop(None, None)
        session = self.sessions[self.key]
        config = self.settings["models"].get(session["model"])
        if not config:
            self.configure()
            return
        if not Path(session["workspace"]).is_dir():
            self.status.setText("项目目录不存在，请重新选择。")
            return
        # 发送前核对磁盘版本，避免旧窗口覆盖另一端更新的历史。
        if not self.store.path(self.key).exists() or self.store.load(self.key)["updated_at"] != session["updated_at"]:
            self.enter()
            self.status.setText("另一端已更新此会话，请检查后再次发送。")
            return
        data = dict(config=config, text=text, workspace=session["workspace"], messages=list(session["messages"]))
        # Never put a pending or rejected prompt in future model context.
        session["draft"] = text
        session["notice"] = "上次生成未完成。"
        self.save()
        self.text.clear()
        self.empty(False)
        self.chat.follow = True
        self.chat.message(text, True)
        self.busy(True)
        self.warning = ""
        self.partial = ""
        self.started = monotonic()
        self.phase = "正在处理"
        self.update_progress()
        self.progress.start()
        proc = self.process = QProcess(self)
        proc.setWorkingDirectory(str(INSTALL_ROOT))
        proc.started.connect(lambda: proc.write(json.dumps(data).encode()+b"\n"))
        proc.readyReadStandardOutput.connect(lambda: self.receive(proc))
        proc.finished.connect(lambda *_: self.finished(proc))
        proc.errorOccurred.connect(lambda *_: self.finished(proc))
        python = INSTALL_ROOT.parent / "conda_envs/miniagent/bin/python"
        proc.start(str(python) if python.exists() else sys.executable, ["-B", "-m", "miniagent.desktop"])

    # 根据当前执行阶段和已耗时间刷新进度提示。
    def update_progress(self):
        self.status.setText(f"{self.phase}  ·  {monotonic()-self.started:.0f} 秒")

    # 逐行解析子进程发来的 JSON 事件，更新正文、工具卡片和进度。
    # 收到完成事件后写入正式历史，失败时保留草稿供用户重试。
    def receive(self, proc):
        # 只处理当前任务的完整事件，忽略已停止进程迟到的信号。
        while self.process is proc and proc.canReadLine():
            try:
                event = json.loads(bytes(proc.readLine()))
            except ValueError:
                continue
            kind, value = event["kind"], event["value"]
            if kind == "delta":
                self.partial += value
                self.phase = "正在生成"
                self.chat.append(value)
            elif kind == "status":
                self.phase = value
                self.update_progress()
                if value.startswith("PrivacyGate"):
                    self.warning = value
            elif kind == "tool":
                self.tool = self.chat.tool(value[0], value[1])
            elif kind == "result":
                self.tool.set_result(value)
            elif kind == "approve":
                self.phase = "等待确认"
                self.confirm(proc, value)
            elif kind == "done":
                self.progress.stop()
                session = self.sessions[self.key]
                # 整轮成功后才将用户输入、工具结果和回复写入正式历史。
                session["messages"] = value
                if session["title"] == "新会话":
                    session["title"] = session["draft"].splitlines()[0][:50]
                session.pop("draft", None)
                session["notice"] = self.warning
                self.save()
                # 重绘消息前保存工具卡片的展开状态和滚动位置。
                expanded = [toggle.isChecked() for toggle in self.chat.toggles]
                follow = self.chat.follow
                position = self.chat.verticalScrollBar().value()
                self.render()
                for toggle, opened in zip(self.chat.toggles, expanded):
                    toggle.setChecked(opened)
                self.chat.follow = follow
                if not follow:
                    self.chat.verticalScrollBar().setValue(position)
                proc.setProperty("handled", True)
            elif kind in ("error", "failed") and not proc.property("handled"):
                self.interrupted(value if kind == "error" else f"本轮失败（{value}），请检查模型配置与连接。")
                proc.setProperty("handled", True)

    # 处理当前任务中断后的界面状态。
    def interrupted(self, notice):
        self.progress.stop()
        session = self.sessions[self.key]
        session["notice"] = notice
        self.save()
        self.text.setPlainText(session.get("draft", ""))
        self.text.moveCursor(self.text.textCursor().MoveOperation.End)
        if not self.partial:
            self.render()
        self.status.setText(notice)

    # 请求用户确认工具操作。
    def confirm(self, proc, value):
        if self.key in self.approved:
            proc.write(b"true\n")
            return
        dialog = self.approval = QDialog(self)
        dialog.setWindowTitle("确认工作区操作")
        dialog.resize(min(880, self.width()), min(680, self.height()))
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(value[0]+"  ·  "+self.sessions[self.key]["workspace"], "title"))
        details = QScrollArea()
        details.setWidgetResizable(True)
        details.setWidget(ToolDetails(value[1], None, preview=True))
        layout.addWidget(details, 1)
        auto = QCheckBox("本次打开期间，自动批准此会话后续的文件修改、移动和删除")
        layout.addWidget(auto)
        reject = button("拒绝并停止", dialog.reject)
        accept = button("批准", dialog.accept, "navItem")
        reject.setDefault(True)
        accept.setAutoDefault(False)
        line(layout, None, reject, accept)

        # 确认框打开期间任务可能已停止，答复只发给原来的进程。
        def answer(ok):
            if proc is self.process:
                if ok and auto.isChecked():
                    self.approved.add(self.key)
                    self.permission.setCurrentIndex(1)
                proc.write(b"true\n" if ok else b"false\n")
            self.approval = None
            dialog.deleteLater()
        dialog.finished.connect(answer)
        dialog.open()

    # 处理任务结束后的会话保存和界面更新。
    def finished(self, proc):
        if proc is self.process:
            self.receive(proc)
            if not proc.property("handled"):
                self.interrupted("MiniAgent 未正常退出，请检查 Python 环境。")
            self.process = None
            self.busy(False)
            self.text.setFocus()
        proc.deleteLater()

    # 停止当前执行任务。
    def stop(self):
        if self.process:
            proc, self.process = self.process, None
            if self.approval:
                self.approval.reject()
            proc.kill()
            proc.waitForFinished(1000)
            if not proc.property("handled"):
                self.interrupted("已停止，已完成的工具操作依然有效。")
            self.busy(False)

    # 处理窗口关闭时的资源清理。
    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)


# 创建独立 MiniAgent 窗口并启动 Qt 事件循环。
def main():
    configure_input_method()
    app = QApplication(sys.argv)
    app.privacygate_input = PinyinInput(app)
    app.setStyle("Fusion")
    widget = MiniAgent()
    widget.resize(1160, 800)
    widget.enter()
    widget.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
