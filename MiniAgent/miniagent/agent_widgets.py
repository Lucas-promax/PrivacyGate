"""Widgets for conversations and the MiniAgent composer."""
import json
import re

from PySide6.QtCore import QEvent, Qt, Signal, QTimer
from PySide6.QtGui import QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
    QLabel, QTextBrowser, QVBoxLayout, QWidget,
)


class Composer(QPlainTextEdit):
    submit = Signal()
    complete = Signal()
    dismiss = Signal()
    browse = Signal(int)

    # 初始化消息输入框和命令补全状态。
    def __init__(self):
        super().__init__()
        self.composing = False
        self.suggesting = False
        self.setObjectName("prompt")
        self.setProperty("literalCommands", True)
        self.setPlaceholderText("描述任务，或输入 / 查看命令")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.document().documentLayout().documentSizeChanged.connect(self.fit)
        self.fit()

    # 根据输入内容调整编辑框高度。
    def fit(self, *_):
        lines = self.document().lineCount()
        self.setFixedHeight(max(58, min(174, self.fontMetrics().lineSpacing()*lines + 20)))

    # 处理输入法组合文本事件。
    def inputMethodEvent(self, event):
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    # 在 Qt 处理焦点切换前拦截补全键，避免 Tab 跳到其他控件。
    def event(self, event):
        # Qt handles Tab for focus traversal before keyPressEvent.
        if (event.type() == QEvent.KeyPress and event.key() == Qt.Key_Tab and not event.modifiers()
                and self.suggesting and not self.composing):
            self.complete.emit()
            return True
        if (event.type() == QEvent.ShortcutOverride and event.key() == Qt.Key_Escape
                and (self.suggesting or self.isReadOnly())):
            event.accept()
            return True
        return super().event(event)

    # 处理输入框提交及换行等快捷键。
    def keyPressEvent(self, event):
        if not self.composing and not event.modifiers():
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.submit.emit()
                return
            if event.key() == Qt.Key_Escape:
                self.dismiss.emit()
                return
            if self.suggesting and event.key() in (Qt.Key_Up, Qt.Key_Down):
                self.browse.emit(1 if event.key() == Qt.Key_Down else -1)
                return
        super().keyPressEvent(event)


class Message(QTextBrowser):
    # 创建用于显示用户或助手消息的文本控件。
    def __init__(self, content, user=False):
        super().__init__()
        self.setObjectName("userMessage" if user else "answer")
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self.fit)
        if user:
            self.setPlainText(content)
        else:
            self.document().setMarkdown(content, QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML)
        self.fit()

    # 控制消息富文本中的资源加载。
    def loadResource(self, kind, url):
        # A model cannot cause the desktop to fetch images or read local files.
        return None

    # 根据可用宽度调整消息显示高度。
    def fit(self, *_):
        self.setFixedHeight(int(self.document().size().height()) + 4)

    # 将滚轮事件交给外层会话视图。
    def wheelEvent(self, event):
        event.ignore()


class ToolText(QPlainTextEdit):
    """Compact output that scrolls internally only for large results."""
    # 创建只读工具详情框，根据内容调整高度。
    def __init__(self, value):
        super().__init__()
        self.setObjectName("toolContent")
        self.setReadOnly(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setPlainText(value)
        self.document().documentLayout().documentSizeChanged.connect(self.fit)
        self.fit()

    # 窗口宽度变化后重新计算文本高度。
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    # 调整工具详情文本显示尺寸。
    def fit(self, *_):
        line = self.fontMetrics().lineSpacing()
        self.setFixedHeight(min(16, max(1, self.document().lineCount()))*line + 14)

    # 工具结果滚到边界时，将滚轮事件交给外层会话视图。
    def wheelEvent(self, event):
        bar = self.verticalScrollBar()
        if (event.angleDelta().y() > 0 and bar.value() == 0) or (
                event.angleDelta().y() < 0 and bar.value() == bar.maximum()):
            event.ignore()
        else:
            super().wheelEvent(event)


TOOL_NAMES = {
    "read_file": "读取文件", "write_file": "写入文件", "replace_text": "替换文本", "list_directory": "查看目录",
    "shell": "运行命令", "delete_path": "删除路径", "copy_path": "复制路径",
    "move_path": "移动路径", "create_directory": "创建目录",
}


class ToolDetails(QFrame):
    # 组装工具参数和执行结果的详情面板。
    def __init__(self, arguments, result, *, name="", preview=False):
        super().__init__()
        self.name = name
        self.setObjectName("toolDetails")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(4)
        try:
            data = arguments if isinstance(arguments, dict) else json.loads(arguments)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            for field, value in data.items():
                title = {"path": "路径", "command": "命令", "content": "文件内容", "old": "修改前",
                         "new": "修改后", "source": "来源", "destination": "目标"}.get(field, field)
                self.section(title, value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        else:
            self.section("参数", arguments)
        if not preview:
            self.result = self.section("执行结果", "")
            self.set_result(result)

    # 创建工具调用详情中的展示区块。
    def section(self, title, text):
        bar = QHBoxLayout()
        caption = QLabel()
        caption.setObjectName("hint")
        caption.setTextFormat(Qt.PlainText)
        caption.setText(title)
        bar.addWidget(caption, 1)
        view = ToolText(text)
        copy = QPushButton("复制")
        copy.setObjectName("quiet")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(view.toPlainText()))
        bar.addWidget(copy)
        self.layout().addLayout(bar)
        self.layout().addWidget(view)
        return view

    # 更新对应工具调用的结果展示。
    def set_result(self, result):
        if result and self.name in {"write_file", "replace_text", "delete_path", "copy_path", "move_path", "create_directory"}:
            try:
                data = json.loads(result)
                path = data["written" if self.name in {"write_file", "replace_text"} else "path"]
            except (KeyError, TypeError, ValueError):
                pass
            else:
                result = f"{TOOL_NAMES[self.name]}成功 · {path}"
        self.result.setPlainText("执行中…" if result is None else result or "（无输出）")
        self.result.fit()


class Transcript(QScrollArea):
    # 初始化会话滚动区和消息列表。
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setObjectName("conversation")
        self.inner = QWidget()
        self.inner.setObjectName("messages")
        self.setWidget(self.inner)
        self.box = QVBoxLayout(self.inner)
        self.box.setSpacing(16)
        self.box.setContentsMargins(6, 20, 10, 16)
        self.box.setAlignment(Qt.AlignTop)
        self.follow = True
        self.relayout = QTimer(self, singleShot=True, interval=0)
        self.relayout.timeout.connect(self.fit_messages)
        self.verticalScrollBar().rangeChanged.connect(self.scroll)
        self.verticalScrollBar().valueChanged.connect(self.track)
        self.clear()

    # 调整会话宽度并重新排列消息。
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()

    # 调整会话内容的排版尺寸。
    def reflow(self):
        self.relayout.start()

    # 更新所有消息组件的显示高度。
    def fit_messages(self):
        limit = max(120, int(self.viewport().width()*.76))
        for bubble, view in self.questions:
            metrics = view.fontMetrics()
            natural = max((metrics.horizontalAdvance(line[:160]) for line in view.toPlainText().splitlines()), default=0)
            bubble.setMaximumWidth(min(limit, max(72, natural+48)))
        for view in self.parts:
            view.fit()

    # 跟踪会话内容的滚动位置。
    def track(self, position):
        # 离底部不足 30 像素时继续跟随新消息，向上翻阅时保留当前位置。
        self.follow = position >= self.verticalScrollBar().maximum()-30

    # 将会话视图滚动至相应位置。
    def scroll(self, _, maximum):
        if self.follow:
            self.verticalScrollBar().setValue(maximum)

    # 清空会话展示内容。
    def clear(self):
        while self.box.count():
            item = self.box.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.follow = True
        self.parts = []
        self.questions = []
        self.toggles = []
        self.live = None

    # 获取会话展示中的纯文本。
    def toPlainText(self):
        return "\n".join(part.toPlainText() for part in self.parts)

    # 按角色渲染一条完整消息。助手回复中的代码块单独展示，用户输入按原文显示。
    def message(self, content, user=False):
        if not content:
            return
        bubble = QFrame()
        bubble.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        bubble.setObjectName("question" if user else "reply")
        column = QVBoxLayout(bubble)
        column.setContentsMargins(*((16, 10, 16, 10) if user else (2, 2, 2, 2)))
        if not user:
            pieces = re.split(r"(?m)^```([^\n`]*)\n(.*?)^```[ \t]*$", content, flags=re.DOTALL)
            # 正则的两个捕获组也会进入分割结果，每组三项依次为正文、语言和代码。
            for i in range(0, len(pieces), 3):
                if pieces[i].strip():
                    view = Message(pieces[i].strip())
                    column.addWidget(view)
                    self.parts.append(view)
                if i+2 < len(pieces):
                    self.code(column, pieces[i+1], pieces[i+2])
        else:
            view = Message(content, True)
            column.addWidget(view)
            self.parts.append(view)
        if user:
            holder = QWidget()
            holder.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            line = QHBoxLayout(holder)
            line.setContentsMargins(0, 0, 0, 0)
            line.addStretch(1)
            line.addWidget(bubble, 4)
            self.questions.append((bubble, view))
            self.reflow()
            self.box.addWidget(holder)
        else:
            self.box.addWidget(bubble)
            copy = QPushButton("复制回复")
            copy.setObjectName("quiet")
            copy.clicked.connect(lambda: QApplication.clipboard().setText(content))
            self.box.addWidget(copy, 0, Qt.AlignLeft)
        self.live = None

    # 展示消息中的代码内容。
    def code(self, column, language, source):
        block = QFrame()
        block.setObjectName("codeBlock")
        box = QVBoxLayout(block)
        bar = QHBoxLayout()
        title = QLabel()
        title.setTextFormat(Qt.PlainText)
        title.setText(language[:40] or "代码")
        bar.addWidget(title, 1)
        copy = QPushButton("复制代码")
        copy.setObjectName("quiet")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(source))
        bar.addWidget(copy)
        box.addLayout(bar)
        view = Message(source.rstrip("\n"), True)
        view.setObjectName("codeText")
        box.addWidget(view)
        self.parts.append(view)
        column.addWidget(block)

    # 将文本消息加入会话视图。
    def append(self, text):
        # 流式片段共用一个文本控件，整轮结束后再按完整消息排版。
        if self.live is None:
            self.live = Message("")
            self.parts.append(self.live)
            self.box.addWidget(self.live)
        cursor = QTextCursor(self.live.document())
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text)

    # 将工具调用详情加入会话视图。
    def tool(self, name, arguments, result=None):
        self.live = None
        details = ToolDetails(arguments, result, name=name)
        details.hide()
        title = TOOL_NAMES.get(name, name)
        toggle = QPushButton("›   "+title)
        self.toggles.append(toggle)
        toggle.setToolTip(name)
        toggle.setObjectName("toolCall")
        toggle.setCheckable(True)
        toggle.setCursor(Qt.PointingHandCursor)

        # 展开或收起工具详情，保持标题在当前视口中的位置。
        def expand(opened):
            # Keep the clicked header in place while the transcript grows.
            self.follow = False
            toggle.setText(("⌄   " if opened else "›   ")+title)
            details.setVisible(opened)
            self.reflow()
        toggle.toggled.connect(expand)
        self.box.addWidget(toggle)
        self.box.addWidget(details)
        return details
