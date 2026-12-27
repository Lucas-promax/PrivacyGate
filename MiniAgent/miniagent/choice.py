"""In-window choices shared by the standalone and embedded desktops."""
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QComboBox, QListView, QWidget


class ChoiceBox(QComboBox):
    """Avoid native popup windows and their separate WSL compositor surfaces."""

    # 在窗口内创建与下拉框共用数据的选项列表。
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self._list = QListView(self)
        self._list.hide()
        self._list.setObjectName("choiceList")
        self._list.setEditTriggers(QListView.NoEditTriggers)
        self._list.setCursor(Qt.PointingHandCursor)
        self._list.setMouseTracking(True)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list.setVerticalScrollMode(QListView.ScrollPerPixel)
        self._list.clicked.connect(self._pick)
        self._list.setModel(self.model())
        self.model().modelAboutToBeReset.connect(self.hidePopup)
        self.model().rowsAboutToBeRemoved.connect(self.hidePopup)
        self._open = False

    # 返回用于显示选项的控件。
    def view(self):
        return self._list

    # 提交当前选择并更新选项状态。
    def _pick(self, index):
        if not self._open or not index.isValid() or not (
                index.flags() & Qt.ItemIsEnabled and index.flags() & Qt.ItemIsSelectable):
            return
        row = index.row()
        self.hidePopup()
        self.setCurrentIndex(row)
        self.activated.emit(row)

    # 左键点击时切换下拉列表的显示状态。
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self._open:
                self.hidePopup()
            else:
                self.showPopup()
        event.accept()

    # 消费鼠标释放事件，避免重复触发下拉操作。
    def mouseReleaseEvent(self, event):
        event.accept()

    # 忽略滚轮选项切换，让外层页面滚动。
    def wheelEvent(self, event):
        event.ignore()

    # 显示窗口内的下拉选项。
    def showPopup(self):
        if self._open or not self.count() or not self.isEnabled():
            return
        window = self.window()
        menu = self._list
        menu.setParent(window)
        menu.setFont(self.font())
        menu.ensurePolished()
        self._open = True
        self._position()
        if not self._open:
            return
        current = self.model().index(max(0, self.currentIndex()), 0)
        menu.setCurrentIndex(current)
        menu.show()
        menu.raise_()
        menu.scrollTo(current)
        menu.setFocus(Qt.PopupFocusReason)
        QApplication.instance().installEventFilter(self)

    # 根据控件位置调整下拉面板布局。
    def _position(self):
        window = self.window()
        menu = self._list
        anchor = self.mapTo(window, QPoint())
        gap = 4
        above = anchor.y() - gap
        below = window.height() - anchor.y() - self.height() - gap
        height = sum(menu.sizeHintForRow(i) for i in range(min(self.count(), 8))) + 2*menu.frameWidth()
        width = min(window.width(), max(self.width(), menu.sizeHintForColumn(0)+32))
        upwards = above > below and (below < height or anchor.y() >= window.height()*2/3)
        height = min(height, max(above, below))
        if height <= 0:
            self.hidePopup()
            return
        x = min(max(0, anchor.x()), window.width()-width)
        y = above-height if upwards else anchor.y()+self.height()+gap
        menu.setGeometry(x, y, width, height)

    # 隐藏当前下拉选项面板。
    def hidePopup(self):
        if not self._open:
            return
        self._open = False
        QApplication.instance().removeEventFilter(self)
        self._list.hide()
        self._list.setParent(self)
        self.setFocus(Qt.PopupFocusReason)
        self.update()

    # 处理与选项面板有关的交互事件。
    def eventFilter(self, watched, event):
        if not self._open:
            return False
        if not isinstance(watched, QWidget):
            return False
        kind = event.type()
        menu = self._list
        if kind == QEvent.Wheel:
            if watched is not menu and not menu.isAncestorOf(watched):
                self.hidePopup()
        elif kind == QEvent.MouseButtonPress:
            if watched not in (self, menu) and not menu.isAncestorOf(watched):
                self.hidePopup()
        elif kind in (QEvent.Hide, QEvent.Move, QEvent.Resize, QEvent.WindowDeactivate):
            if watched in (self, self.window()) or watched.isAncestorOf(self):
                if kind in (QEvent.Move, QEvent.Resize):
                    self._position()
                else:
                    self.hidePopup()
        elif kind in (QEvent.KeyPress, QEvent.ShortcutOverride) and watched in (self, menu):
            if event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space, Qt.Key_Tab):
                event.accept()
                if kind == QEvent.KeyPress:
                    if event.key() == Qt.Key_Escape:
                        self.hidePopup()
                    else:
                        self._pick(menu.currentIndex())
                return True
        return False
