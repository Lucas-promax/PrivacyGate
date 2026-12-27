"""Qt candidate panel shared by PrivacyGate and the standalone MiniAgent."""

from functools import lru_cache
import os

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTextEdit


BATCH = 8
MAX_PINYIN = 48


class PinyinInput(QObject):
    mode_changed = Signal()
    unavailable = Signal()

    # 初始化输入法模式、组合文本和候选面板状态。
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.local = bool(os.getenv("WSL_DISTRO_NAME") and os.getenv("QT_IM_MODULE") in (None, "compose")
                          and not os.getenv("QT_IM_MODULES") and "fcitx" not in os.getenv("XMODIFIERS", ""))
        self.smart = None
        self.try_smart = self.local
        self.system_default = not self.local
        self.preferred = {}
        self.consumed = {}
        self.chinese = False
        self.shift_only = False
        self.params = None
        self.pending = ""
        self.options = []
        self.page = 0
        self.target = None
        self.placeholder = None
        self.panel = None
        self.sending_event = False
        app.installEventFilter(self)
        app.focusChanged.connect(self.focus_changed)

    # 切换应用内拼音输入功能。
    def toggle(self):
        if self.pending:
            self.commit(self.pending)
        self.chinese = not self.chinese
        self.local = self.chinese or not self.system_default
        self.mode_changed.emit()

    # 根据焦点控件更新输入法状态。
    def focus_changed(self, old, new):
        if self.target is not None and self.target is not new:
            self.cancel()
        self.shift_only = False

    # 只处理可编辑的普通文本输入框，跳过密码框和斜杠命令。
    # 根据按键更新拼音、切换候选或提交选词，未处理的事件交回 Qt。
    def eventFilter(self, watched, event):
        if self.sending_event or not self.local:
            return False
        event_type = event.type()
        if event_type == QEvent.Type.InputMethod and event.preeditString() and self.target is watched:
            self.cancel()
            return False
        if event_type not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride):
            return False

        target = watched
        if not isinstance(target, (QLineEdit, QPlainTextEdit, QTextEdit)) or target.isReadOnly():
            return False

        if isinstance(target, QLineEdit) and (target.echoMode() != QLineEdit.EchoMode.Normal
                                              or target.property("secretInput")):
            return False
        if target.property("literalCommands") and target.toPlainText().startswith("/") and not self.pending:
            return False
        key = event.key()
        mods = event.modifiers()
        other_modifiers = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
        if event_type == QEvent.Type.ShortcutOverride:
            if self.pending and key in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space,
                                         Qt.Key.Key_PageUp, Qt.Key.Key_PageDown, Qt.Key.Key_Tab):
                event.accept()
                return True
            return False
        if key == Qt.Key.Key_Shift:
            if event_type == QEvent.Type.KeyPress:
                self.shift_only = not event.isAutoRepeat() and not bool(mods & other_modifiers)
            elif self.shift_only and not event.isAutoRepeat():
                self.shift_only = False
                self.toggle()
                return True
            return False
        if event_type == QEvent.Type.KeyRelease:
            return False
        self.shift_only = False
        if not self.chinese:
            return False
        if mods & other_modifiers:
            if self.pending:
                self.cancel()
            return False

        char = event.text()
        if not mods & Qt.KeyboardModifier.ShiftModifier and (
            len(char) == 1 and "a" <= char <= "z" or char == "'" and self.pending
        ):
            if len(self.pending) >= MAX_PINYIN:
                return True
            self.target = target
            self.pending += char
            self.update_composition()
            return True
        if not self.pending:
            return False
        if key == Qt.Key.Key_Escape:
            self.cancel()
            return True
        if key == Qt.Key.Key_Backspace:
            self.pending = self.pending[:-1]
            if self.pending:
                self.update_composition()
            else:
                self.cancel()
            return True
        if key in (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp, Qt.Key.Key_Equal, Qt.Key.Key_Minus):
            change = 1 if key in (Qt.Key.Key_PageDown, Qt.Key.Key_Equal) else -1
            self.page = min(max(0, self.page + change), max(0, (len(self.options) - 1) // BATCH))
            self.show_candidates()
            return True
        if key == Qt.Key.Key_Space:
            if self.options:
                self.choose(self.options[self.page * BATCH])
            else:
                self.commit(self.pending)
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.commit(self.pending)
            return True
        if len(char) == 1 and "1" <= char <= str(BATCH):
            index = self.page * BATCH + int(char) - 1
            if index < len(self.options):
                self.choose(self.options[index])
                return True
        if self.options:
            word = self.options[self.page * BATCH]
            self.commit(word + self.pending[self.consumed_length(word):])
        else:
            self.commit(self.pending)
        return False

    # 优先使用系统 libpinyin，缺少词库时用 Pinyin2Hanzi 分词和排序。
    # 记录候选消耗的拼音长度，支持只选取开头几个音节。
    def candidates(self, pinyin):
        if self.try_smart:
            self.try_smart = False
            try:
                from .libpinyin import SmartPinyin
                self.smart = SmartPinyin()
                self.app.aboutToQuit.connect(self.smart.close)
            except (OSError, AttributeError, ImportError):
                pass
        if self.smart:
            words = self.smart.candidates(pinyin)
            preferred = self.preferred.get(pinyin)
            if preferred in words:
                words.remove(preferred)
                words.insert(0, preferred)
            return words
        if self.params is None:
            from Pinyin2Hanzi import DefaultDagParams

            self.params = DefaultDagParams()
        from Pinyin2Hanzi import dag

        # 枚举当前拼音可用的音节切分方式。
        @lru_cache(maxsize=None)
        def split(letters):
            if not letters:
                return [()]
            if letters[0] == "'":
                return split(letters[1:])
            parts = []
            for length in range(min(6, len(letters)), 0, -1):
                syllable = letters[:length]
                if syllable in self.params.char_dict:
                    for suffix in split(letters[length:]):
                        parts.append((syllable, *suffix))
                        if len(parts) >= 5:
                            return parts
            return parts

        options = {}
        # Offer shorter words on the first page, keeping the remaining preedit.
        paths = split(pinyin)
        prefix = pinyin
        while not paths and prefix:
            prefix = prefix[:-1]
            paths = split(prefix)
        if not paths or not paths[0]:
            return []
        for syllables in paths:
            if syllables:
                for result in dag(self.params, syllables, path_num=33, log=True):
                    options.setdefault("".join(result.path), len(prefix))
        ranked = list(options)
        preferred = self.preferred.get(prefix)
        if preferred in options:
            ranked.remove(preferred)
            ranked.insert(0, preferred)
        shorter = []
        for count in range(min(3, len(paths[0]) - 1), 0, -1):
            part = paths[0][:count]
            end = 0
            for syllable in part:
                end = prefix.index(syllable, end) + len(syllable)
            for result in dag(self.params, part, path_num=3, log=True):
                word = "".join(result.path)
                if word not in options:
                    # 短词只消耗前几个音节，记录它在原始拼音中的结束位置。
                    options[word] = end
                    shorter.append(word)
        self.consumed = options
        return ranked[:4] + shorter[:4] + ranked[4:] + shorter[4:]

    # 计算选中词对应的拼音长度。
    def consumed_length(self, word):
        end = self.smart.choose(word) if self.smart else self.consumed[word]
        return end if 0 < end <= len(self.pending) else len(self.pending)

    # 提交选中词并记住偏好，剩余拼音继续参与下一次选词。
    def choose(self, word):
        end = self.consumed_length(word)
        if len(self.preferred) >= 256:
            self.preferred.pop(next(iter(self.preferred)))
        self.preferred[self.pending[:end]] = word
        remaining = self.pending[end:].lstrip("'")
        target = self.target
        self.commit(word)
        # 选词后若焦点仍在原输入框，继续为剩余拼音生成候选。
        if remaining and self.app.focusWidget() is target:
            self.target = target
            self.pending = remaining
            self.update_composition()

    # 更新拼音预编辑文本和候选项。
    def update_composition(self):
        self.page = 0
        try:
            self.options = self.candidates(self.pending)
        except (ImportError, OSError, ValueError, KeyError, TypeError):
            self.commit(self.pending)
            self.chinese = False
            self.local = not self.system_default
            self.mode_changed.emit()
            self.unavailable.emit()
            return
        # QPlainTextEdit otherwise paints its hint underneath the preedit.
        if self.placeholder is None and self.target.placeholderText():
            self.placeholder = self.target.placeholderText()
            self.target.setPlaceholderText("")
        self.send_event(QInputMethodEvent(self.pending, []))
        self.show_candidates()

    # 向目标输入控件发送输入法事件。
    def send_event(self, event):
        # 标记输入法自身发出的事件，避免事件过滤器重复处理。
        self.sending_event = True
        try:
            QApplication.sendEvent(self.target, event)
        finally:
            self.sending_event = False

    # 取消当前拼音组合输入。
    def cancel(self):
        if self.target is not None:
            self.send_event(QInputMethodEvent())
        self.reset()

    # 将选中的候选词提交到目标输入框。
    def commit(self, text):
        if self.target is not None:
            event = QInputMethodEvent()
            event.setCommitString(text)
            self.send_event(event)
        self.reset()

    # 重置拼音输入状态。
    def reset(self):
        if self.placeholder is not None:
            if self.target is not None and not self.target.placeholderText():
                self.target.setPlaceholderText(self.placeholder)
            self.placeholder = None
        self.target = None
        self.pending = ""
        self.options = []
        self.page = 0
        if self.panel is not None:
            self.panel.hide()
            self.panel.deleteLater()
            self.panel = None

    # 展示当前拼音对应的候选词面板。
    def show_candidates(self):
        if self.panel is not None:
            self.panel.hide()
            self.panel.deleteLater()
        window = self.target.window()
        self.panel = QFrame(window)
        self.panel.setObjectName("imePanel")
        self.panel.setAutoFillBackground(True)
        self.panel.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QGridLayout(self.panel)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(4)
        caption = self.pending
        if len(self.options) > BATCH:
            caption += f"   {self.page + 1}/{(len(self.options) - 1) // BATCH + 1}"
        layout.addWidget(QLabel(caption), 0, 0, 1, 3)
        batch = self.options[self.page * BATCH:(self.page + 1) * BATCH]
        for index, value in enumerate(batch, 1):
            title = value if len(value) <= 7 else value[:7] + "…"
            candidate = QPushButton(f"{index}  {title}")
            candidate.setToolTip(value)
            candidate.setAutoDefault(False)
            candidate.setObjectName("imeCandidate")
            candidate.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            candidate.clicked.connect(lambda checked=False, text=value: self.choose(text))
            layout.addWidget(candidate, 1 + (index - 1) // 3, (index - 1) % 3)
        self.panel.adjustSize()
        caret = self.target.inputMethodQuery(Qt.InputMethodQuery.ImCursorRectangle)
        if isinstance(caret, QRectF):
            caret = caret.toRect()
        if not isinstance(caret, QRect):
            caret = self.target.rect()
        area = self.target.viewport() if isinstance(self.target, (QPlainTextEdit, QTextEdit)) else self.target
        origin = area.mapTo(window, caret.bottomLeft() + QPoint(0, 7))
        y = origin.y() if origin.y() + self.panel.height() <= window.height() else (
            area.mapTo(window, caret.topLeft()).y() - self.panel.height() - 5
        )
        x = min(origin.x(), window.width() - self.panel.width() - 8)
        self.panel.move(max(5, x), max(5, y))
        self.panel.raise_()
        self.panel.show()
