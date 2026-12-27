"""Lightweight native painting and navigation transitions."""

from PySide6.QtCore import QEasingCurve, QPoint, QRectF, Qt, QVariantAnimation, QPropertyAnimation
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QPushButton, QStackedWidget


GLYPHS = {
    "agent": (((3,5),(21,5),(21,17),(11,17),(6,21),(6,17),(3,17),(3,5)), ((8,10),(8,12)), ((16,10),(16,12))),
    "monitor": (((2,12),(7,12),(10,4),(14,20),(17,12),(22,12)),),
    "history": (((3,8),(6,4),(14,3),(20,8),(20,16),(14,21),(6,20),(3,16)), ((12,7),(12,12),(16,14))),
    "logs": (((4,5),(20,5)), ((4,12),(20,12)), ((4,19),(15,19))),
    "scan": (((3, 6), (3, 3), (7, 3)), ((17, 3), (21, 3), (21, 6)), ((2, 12), (22, 12)),
             ((3, 18), (3, 21), (7, 21)), ((17, 21), (21, 21), (21, 18))),
    "admin": (((12, 2), (21, 6), (20, 15), (12, 22), (4, 15), (3, 6), (12, 2)), ((12, 9), (12, 14))),
    "shield": (((12, 2), (21, 6), (21, 11), (19, 16), (16, 19), (12, 22),
                (8, 19), (5, 16), (3, 11), (3, 6), (12, 2)), ((8, 12), (11, 15), (16, 9))),
    "overview": (((3, 11), (12, 3), (21, 11)), ((5, 10), (5, 20), (10, 20), (10, 14), (14, 14),
                 (14, 20), (19, 20), (19, 10))),
    "routes": (((4, 5), (20, 5)), ((4, 12), (20, 12)), ((4, 19), (20, 19)),
               ((8, 3), (8, 7)), ((16, 10), (16, 14)), ((10, 17), (10, 21))),
    "semantic": (((5, 3), (15, 3), (19, 7), (19, 21), (5, 21), (5, 3)),
                 ((15, 3), (15, 7), (19, 7)), ((8, 11), (16, 11)), ((8, 15), (14, 15))),
    "preview": (((9, 3), (15, 3)), ((10, 3), (10, 11), (5, 19), (6, 21), (18, 21),
                  (19, 19), (14, 11), (14, 3)), ((8, 16), (16, 16))),
    "debug": (((4, 4), (20, 4), (20, 20), (4, 20), (4, 4)), ((8, 9), (11, 12), (8, 15)),
              ((13, 15), (17, 15))),
    "fullscreen": (((4, 9), (4, 4), (9, 4)), ((15, 4), (20, 4), (20, 9)),
                   ((20, 15), (20, 20), (15, 20)), ((9, 20), (4, 20), (4, 15))),
    "restore": (((9, 4), (9, 9), (4, 9)), ((15, 4), (15, 9), (20, 9)),
                ((20, 15), (15, 15), (15, 20)), ((4, 15), (9, 15), (9, 20))),
    "moon": (((14, 3), (12, 7), (12, 11), (15, 14), (19, 14), (22, 12), (20, 18), (16, 21),
              (10, 21), (5, 18), (3, 13), (4, 8), (8, 4), (14, 3)),),
    "sun": (((12, 2), (12, 4)), ((12, 20), (12, 22)), ((2, 12), (4, 12)), ((20, 12), (22, 12)),
            ((5, 5), (6.5, 6.5)), ((19, 19), (17.5, 17.5)), ((19, 5), (17.5, 6.5)), ((5, 19), (6.5, 17.5))),
    "copy": (((8, 8), (20, 8), (20, 20), (8, 20), (8, 8)), ((16, 5), (4, 5), (4, 16))),
    "account": (((4, 21), (5, 18), (8, 16), (16, 16), (19, 18), (20, 21)),),
    "chevron": (((5, 9), (12, 16), (19, 9)),),
}
CIRCLES = {"account": (8, 3, 8, 8), "sun": (7, 7, 10, 10)}


# 根据图标类型及绘制参数绘制图形。
def draw_icon(painter, name, rect, colour):
    painter.save()
    painter.translate(rect.topLeft())
    painter.scale(rect.width() / 24, rect.height() / 24)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(colour), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for line in GLYPHS[name]:
        path = QPainterPath()
        path.moveTo(*line[0])
        for point in line[1:]:
            path.lineTo(*point)
        painter.drawPath(path)
    if name in CIRCLES:
        painter.drawEllipse(QRectF(*CIRCLES[name]))
    painter.restore()


# 生成指定尺寸和颜色的 Qt 图标。
def icon(name, colour, size=22):
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    draw_icon(painter, name, QRectF(0, 0, size, size), colour)
    painter.end()
    return QIcon(pixmap)


class SlideStack(QStackedWidget):
    # 初始化页面切换动画。
    def __init__(self):
        super().__init__()
        self.motion = QPropertyAnimation(self)
        self.motion.setPropertyName(b"pos")
        self.motion.setDuration(165)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.target_position = QPoint()

    # 完成页面切换动画并整理控件状态。
    def finish_motion(self):
        if self.motion.state() == QPropertyAnimation.State.Running:
            # 窗口缩放或快速切页会打断动画，先把旧页面移到最终位置。
            self.motion.stop()
            self.motion.targetObject().move(self.target_position)

    # 切换到指定页面并执行过渡动画。
    def show_page(self, widget):
        if self.currentWidget() == widget:
            return
        direction = 1 if self.indexOf(widget) > self.currentIndex() else -1
        self.finish_motion()
        self.setCurrentWidget(widget)
        if self.isVisible():
            self.target_position = widget.pos()
            self.motion.setTargetObject(widget)
            self.motion.setStartValue(self.target_position + QPoint(0, 11 * direction))
            self.motion.setEndValue(self.target_position)
            self.motion.start()

    # 窗口大小变化前结束正在进行的切页动画。
    def resizeEvent(self, event):
        self.finish_motion()
        super().resizeEvent(event)


class NavButton(QPushButton):
    # 创建带图标和悬停动画的导航按钮。
    def __init__(self, title, glyph, action):
        super().__init__(title)
        self.glyph = glyph
        self.dark = False
        self.text_size = 16
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.setMinimumHeight(52)
        self.motion = QVariantAnimation(self)
        self.motion.setDuration(135)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.motion.valueChanged.connect(self.repaint_intensity)
        self.intensity = 0.0
        self.toggled.connect(lambda *_: self.update())
        self.clicked.connect(action)

    # 鼠标进入时启动悬停效果。
    def enterEvent(self, event):
        super().enterEvent(event)
        self.animate_to(1.0)

    # 鼠标离开时恢复默认效果。
    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.animate_to(0.0)

    # 更新导航按钮的动画目标状态。
    def animate_to(self, end):
        self.motion.stop()
        self.motion.setStartValue(self.intensity)
        self.motion.setEndValue(end)
        self.motion.start()

    # 刷新导航按钮的动画绘制强度。
    def repaint_intensity(self, value):
        self.intensity = float(value)
        self.update()

    # 绘制导航按钮及其交互状态。
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 2, -1, -2)
        active = self.isChecked()
        colour = QColor("#dcd5ff" if self.dark else "#4d3bb2")
        if active or self.intensity > 0:
            background = QColor("#36315b" if self.dark else "#e9e4ff")
            strength = 1.0 if active else self.intensity * (0.75 if self.isDown() else 0.50)
            background.setAlphaF(strength)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(rect, 12, 12)
        if active:
            painter.setBrush(colour)
            painter.drawRoundedRect(QRectF(2, rect.center().y() - 11, 3, 22), 1.5, 1.5)
        elif not self.isEnabled():
            colour = QColor("#81809a" if self.dark else "#77748a")
        else:
            colour = QColor("#c9c6df" if self.dark else "#514d68")
        if self.hasFocus() and self.window().focusWidget() is self:
            focus = QColor(colour)
            focus.setAlpha(115)
            painter.setPen(QPen(focus, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 10, 10)
        draw_icon(painter, self.glyph, QRectF(16, rect.center().y() - 11, 22, 22), colour)
        font = self.font()
        font.setPixelSize(self.text_size)
        font.setWeight(font.Weight.DemiBold if active else font.Weight.Medium)
        painter.setFont(font)
        painter.setPen(colour)
        painter.drawText(rect.adjusted(49, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter, self.text())


class AvatarButton(QPushButton):
    # 初始化头像按钮和绘制状态。
    def __init__(self, size, action):
        super().__init__()
        self.setAccessibleName("我的账号")
        self.setToolTip("我的账号")
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(action)
        self.username = ""
        self.pixmap = QPixmap()

    # 更新头像图片数据。
    def set_avatar(self, username, pixmap):
        self.username = username
        self.pixmap = pixmap
        self.update()

    # 绘制圆形头像及按钮状态。
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        hues = ("#6951cd", "#495bbd", "#337d76", "#995583")
        colour = QColor(hues[sum(map(ord, self.username)) % len(hues)])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour.darker(112) if self.isDown() else colour)
        painter.drawEllipse(rect)
        if not self.pixmap.isNull():
            mask = QPainterPath()
            mask.addEllipse(rect)
            painter.save()
            painter.setClipPath(mask)
            painter.drawPixmap(rect, self.pixmap, QRectF(self.pixmap.rect()))
            painter.restore()
        elif self.username:
            text = self.username[:1].upper()
            font = self.font()
            font.setPixelSize(round(rect.width() * 0.45))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        else:
            size = rect.width() * 0.50
            x, y = rect.center().x() - size / 2, rect.center().y() - size / 2
            draw_icon(painter, "account", QRectF(x, y, size, size), "#ffffff")
        if self.underMouse() or self.hasFocus():
            colour.setAlpha(140)
            painter.setPen(QPen(colour, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect.adjusted(-2, -2, 2, 2))
