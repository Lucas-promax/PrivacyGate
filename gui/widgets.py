"""Shared native Qt widgets and styling for the desktop pages."""

from datetime import datetime
from html import escape
import re

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from MiniAgent.miniagent.choice import ChoiceBox
from .motion import draw_icon


LEVELS = {
    1: ("L1  规则", "识别邮箱、凭证等格式明确的内容。"),
    2: ("L2  规则 + 实体", "在规则基础上，用实体模型补充识别人名、地址等实体。"),
    3: ("L3  规则 + 实体 + 语义", "语义模型先分析文本，随后由规则和实体模型 定位精确片段，再按语义策略处理。"),
}
MODES = {"redact": "出站脱敏 · 正文回填", "block": "出站命中即阻断"}
ACTIONS = {
    "completed": "已完成", "privacy_blocked": "隐私阻断", "unsafe_content": "字段不安全",
    "detector_unavailable": "检测器不可用", "upstream_error": "上游错误",
    "upstream_timeout": "上游超时", "invalid_request": "请求无效",
    "invalid_rewrite": "语义改写校验失败", "gate3_error": "语义模型错误",
    "invalid_analysis": "语义分析结果无效",
    "gate3_unavailable": "语义模型未就绪",
    "completed_fallback_history_l1": "部分上下文仅用 L1",
    "memory_pressure": "可用内存不足", "input_size": "输入较长", "history_size": "历史较长",
    "time_budget": "检测时间预算已用尽", "gate2_low_memory": "内存不足，暂不加载 UIE",
    "gate3_low_memory": "内存不足，暂不加载千问", "gate2_cooldown": "UIE 冷却中",
    "gate3_cooldown": "千问冷却中",
    "completed_fallback_l2": "已降至 L2 发送",
    "completed_fallback_l1": "已降至 L1 发送",
    "completed_fallback_partial": "部分字段未脱敏发送",
    "completed_fallback_raw": "检测失败，已发送原文",
    "completed_fallback_response_l1": "工具参数降至 L1 检查",
    "completed_fallback_unrestored": "回填异常，保留上游正文",
    "completed_fallback_response_stopped": "回复校验异常，已停止工具调用",
    "completed_gate3_ignored": "已忽视 Gate 3 并发送",
    "review_edit_requested": "已阻断，等待人工修改",
    "review_expired": "人工确认已超时或客户端已断开",
}
MAPPING_MODES = {"request": "单次请求（内存）", "session": "跨请求会话（内存）",
                 "persistent": "跨请求会话（SQLite 加密）"}


# 创建带指定样式的文本标签。
def label(value, role="", *, wrap=False):
    widget = QLabel(value)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    widget.setWordWrap(wrap)
    return widget


# 创建统一样式的操作按钮。
def button(value, action, role="secondary"):
    widget = QPushButton(value)
    widget.setObjectName(role)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(action)
    return widget


# 创建横向排列的控件布局。
def row(layout, *widgets):
    line = QHBoxLayout()
    for widget in widgets:
        line.addWidget(widget)
    layout.addLayout(line)


# 创建采用统一样式的页面卡片。
def card(title=None, *, role="card"):
    frame = QFrame()
    frame.setObjectName(role)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(26, 22, 26, 22)
    layout.setSpacing(15)
    if title:
        layout.addWidget(label(title, "sectionTitle"))
    return frame, layout


# 创建标准页面容器及布局。
def page(title, subtitle):
    content = QWidget()
    content.setObjectName("page")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(44, 28, 44, 36)
    layout.setSpacing(22)
    heading = QVBoxLayout()
    heading.setSpacing(7)
    heading.addWidget(label(title, "pageTitle"))
    heading.addWidget(label(subtitle, "pageSubtitle", wrap=True))
    layout.addLayout(heading)
    return content, layout


class PageViewport(QScrollArea):
    # 将页面内容放入可滚动的居中容器。
    def __init__(self, content):
        super().__init__()
        self.content = content
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        wrapper = QWidget()
        wrapper.setObjectName("page")
        body = QHBoxLayout(wrapper)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        content.setMaximumWidth(2640)
        body.addStretch()
        body.addWidget(content, 1)
        body.addStretch()
        self.setWidget(wrapper)

    # 根据可视区域尺寸更新内容布局。
    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width()
        gutter = 14 if width < 800 else 24 if width < 1000 else 44 if width < 1380 else 56
        spacious = self.viewport().height() >= 1040
        self.content.layout().setContentsMargins(gutter, 40 if spacious else 28, gutter, 38)
        self.content.layout().setSpacing(27 if spacious else 22)


class SelectBox(ChoiceBox):
    # 绘制下拉选择控件。
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        colour = self.palette().color(self.foregroundRole())
        draw_icon(painter, "chevron", QRectF(self.width() - 24, (self.height() - 16) / 2, 16, 16), colour)


# 创建用于输入或展示多行文本的编辑器。
def editor(placeholder="", *, readonly=False, height=110):
    widget = QPlainTextEdit()
    widget.setReadOnly(readonly)
    widget.setPlaceholderText(placeholder)
    widget.setMinimumHeight(height)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    return widget


class TableHeader(QHeaderView):
    # 创建水平表头。
    def __init__(self, parent):
        super().__init__(Qt.Orientation.Horizontal, parent)

    # 获取表头所使用的字体。
    def heading_font(self):
        font = self.font()
        font.setWeight(QFont.Weight.DemiBold)
        return font

    # 获取指定列的表头文本。
    def heading(self, section):
        model = self.model()
        return str(model.headerData(section, self.orientation(), Qt.ItemDataRole.DisplayRole) or "") if model else ""

    # 计算表头列的所需尺寸。
    def sectionSizeFromContents(self, section):
        metrics = QFontMetrics(self.heading_font())
        return QSize(metrics.horizontalAdvance(self.heading(section)) + 28, max(44, metrics.height() + 20))

    # 绘制指定表头区域。
    def paintSection(self, painter, rect, section):
        dark = self.window().property("privacygateDark")
        painter.save()
        painter.fillRect(rect, QColor("#2a2741" if dark else "#f5f1ff"))
        painter.setFont(self.heading_font())
        painter.setPen(QColor("#f1efff" if dark else "#231f3b"))
        bounds = rect.adjusted(14, 0, -14, 0)
        text = painter.fontMetrics().elidedText(self.heading(section), Qt.TextElideMode.ElideRight, bounds.width())
        painter.drawText(bounds, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.restore()


# 创建配置好的数据表格。
def table(columns, *, stretch=0):
    widget = QTableWidget(0, len(columns))
    header = TableHeader(widget)
    widget.setHorizontalHeader(header)
    widget.setHorizontalHeaderLabels(columns)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(44)
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    widget.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.setMinimumHeight(150)
    return widget


# 将给定数据行填入表格。
def fill_table(widget, rows):
    content = tuple(tuple(str(value) for value in row) for row in rows)
    if content == getattr(widget, "_privacygate_rows", None):
        return
    widget._privacygate_rows = content
    signals_were_blocked = widget.blockSignals(True)
    widget.setUpdatesEnabled(False)
    try:
        widget.clearContents()
        widget.setRowCount(len(content))
        for row, values in enumerate(content):
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(f"<span>{escape(value)}</span>")
                widget.setItem(row, column, item)
    finally:
        widget.setUpdatesEnabled(True)
        widget.blockSignals(signals_were_blocked)


# 将时间戳转换为本地日期时间文本。
def date_time(timestamp):
    if timestamp is None:
        return "—"
    return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M:%S")


# 将检测命中统计转换为展示文本。
def hit_summary(hits):
    return " / ".join(str(hits.get(gate, 0)) for gate in ("gate1", "gate2", "gate3"))


# 根据当前主题生成应用样式表。
def stylesheet(dark=False, scale=1.0):
    if dark:
        bg, sidebar, surface, hover = "#191827", "#201e30", "#232239", "#302d48"
        text, muted, stroke = "#f1efff", "#bbb6d3", "#3a3652"
        accent, accent_hover, pressed, selected, tint = "#c0adff", "#d0c2ff", "#a393e5", "#383257", "#2a2741"
        accent_text, green, cool, bad, error_bg = "#21183c", "#a6eacb", "#293e3d", "#ffbebc", "#512f3a"
        hero_start, hero_end, theme_menu = "#362572", "#493578", "#28253d"
    else:
        bg, sidebar, surface, hover = "#f7f6fc", "#f0edf9", "#ffffff", "#f5f1ff"
        text, muted, stroke = "#231f3b", "#625c78", "#e5e0ee"
        accent, accent_hover, pressed, selected, tint = "#6148ce", "#5239c2", "#442ea6", "#eae3ff", "#f5f1ff"
        accent_text, green, cool, bad, error_bg = "#ffffff", "#23654f", "#e4f6ee", "#9b333a", "#fff0f1"
        hero_start, hero_end, theme_menu = "#413099", "#6851c6", "#ffffff"
    rules = f"""
        QMainWindow, QDialog, QWidget#shell, QWidget#page, QScrollArea {{ background: {bg}; }}
        QWidget {{ color: {text}; font-size: 16px; }}
        QWidget#sidebar {{ background: {sidebar}; border-right: 1px solid {stroke}; }}
        QWidget#topbar {{ background: {bg}; border-bottom: 1px solid {stroke}; }}
        QLabel#brandMark {{ background: {accent}; border-radius: 13px; }}
        QLabel#wordmark {{ font-size: 23px; font-weight: 700; }}
        QLabel#pageTitle {{ font-size: 38px; font-weight: 700; }}
        QLabel#pageSubtitle {{ font-size: 17px; color: {muted}; }}
        QLabel#sectionTitle {{ font-size: 22px; font-weight: 700; }}
        QLabel#dialogTitle {{ font-size: 27px; font-weight: 700; }}
        QLabel#endpoint {{ font-size: 31px; font-weight: 700; color: white; }}
        QLabel#heroTitle {{ font-size: 20px; font-weight: 600; color: white; }}
        QLabel#heroText {{ font-size: 16px; color: #f2ebff; }}
        QLabel#heroBadge {{ font-size: 14px; color: white; background: rgba(255,255,255,0.16);
                             border: 1px solid rgba(255,255,255,0.36); border-radius: 12px; padding: 5px 12px; }}
        QLabel#muted {{ color: {muted}; }}
        QLabel#badge, QLabel#successBadge {{ font-size: 14px; color: {accent}; background: {selected};
                                            padding: 6px 11px; border-radius: 10px; font-weight: 600; }}
        QLabel#successBadge {{ color: {green}; background: {cool}; }}
        QLabel#error {{ color: {bad}; padding: 4px 0; }}
        QLabel#toast, QLabel#toastError {{ padding: 13px 17px; border-radius: 13px;
                                          background: {surface}; border: 1px solid {stroke}; font-weight: 600; }}
        QLabel#toastError {{ color: {bad}; background: {error_bg}; }}
        QFrame#card, QFrame#routeActive {{ border: 1px solid {stroke}; border-radius: 21px; background: {surface}; }}
        QFrame#routeActive {{ border-color: {accent}; }}
        QFrame#hero {{ border-radius: 23px;
                      background: qlineargradient(x1:0,y1:0,x2:1,y2:0.7,
                                                   stop:0 {hero_start}, stop:1 {hero_end}); }}
        QPushButton {{ padding: 9px 17px; border: 1px solid {stroke}; border-radius: 10px;
                       background: {surface}; font-weight: 600; min-height: 22px; }}
        QPushButton:hover {{ background: {hover}; border-color: {accent}; }}
        QPushButton:pressed {{ background: {selected}; border-color: {accent}; }}
        QPushButton:focus, QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus
            {{ border: 1px solid {accent}; }}
        QPushButton#primary {{ background: {accent}; border-color: {accent}; color: {accent_text}; }}
        QPushButton#primary:hover {{ background: {accent_hover}; border-color: {accent_hover}; }}
        QPushButton#primary:pressed {{ background: {pressed}; border-color: {pressed}; }}
        QPushButton#heroPrimary {{ color: #4834a2; background: #ffffff; border-color: #ffffff; }}
        QPushButton#heroPrimary:hover {{ background: #f0eaff; }}
        QPushButton#heroPrimary:pressed {{ background: #ded2ff; }}
        QPushButton#heroSecondary {{ color: white; background: rgba(255,255,255,0.11);
                                     border: 1px solid rgba(255,255,255,0.40); }}
        QPushButton#heroSecondary:hover {{ background: rgba(255,255,255,0.21); }}
        QPushButton#heroSecondary:pressed {{ background: rgba(255,255,255,0.30); }}
        QPushButton#tool {{ padding: 8px; border-radius: 11px; background: transparent; }}
        QPushButton#tool:hover {{ background: {hover}; }}
        QPushButton#tool:pressed {{ background: {selected}; }}
        QPushButton#danger {{ color: {bad}; }}
        QPushButton#segment {{ text-align:center; min-height: 28px; background: {tint}; }}
        QPushButton#segment:checked {{ background: {selected}; color: {accent}; border-color: {accent}; }}
        QPushButton#segment:pressed {{ background: {selected}; }}
        QPushButton:disabled, QPushButton#primary:disabled {{ color: {muted}; background: {hover};
                                                              border-color: {stroke}; font-weight: normal; }}
        QPushButton#heroSecondary:disabled {{ color: #ded4ff; background: rgba(255,255,255,0.06);
                                              border-color: rgba(255,255,255,0.21); }}
        QLineEdit, QPlainTextEdit, QTextBrowser, QComboBox, QSpinBox {{ background: {surface}; border: 1px solid {stroke};
                                                       border-radius: 10px; padding: 9px 12px;
                                                       selection-background-color: {accent};
                                                       selection-color: {accent_text}; }}
        QLineEdit, QComboBox, QSpinBox {{ min-height: 25px; }}
        SelectBox:hover {{ border-color: {accent}; background: {hover}; }}
        QListView#choiceList {{ background:{surface}; color:{text}; border:1px solid {stroke}; }}
        QListView#choiceList::item {{padding:8px 12px;}}
        QListView#choiceList::item:selected {{background:{selected}; color:{accent};}}
        QListView#choiceList::item:hover {{background:{hover}; color:{text};}}
        SelectBox::drop-down {{ border: none; width: 28px; }}
        SelectBox::down-arrow {{ width: 0px; height: 0px; }}
        QPlainTextEdit[readOnly="true"] {{ background: {tint}; }}
        QComboBox QAbstractItemView {{ background: {theme_menu}; selection-background-color: {selected};
                                       selection-color: {text}; }}
        QTableWidget {{ background: {surface}; alternate-background-color: {tint}; border: 1px solid {stroke};
                       border-radius: 10px; gridline-color: {stroke}; selection-background-color: {selected};
                       selection-color: {text}; }}
        QTableWidget::item {{ padding: 4px 8px; }}
        QFrame#imePanel {{ background: {surface}; border: 1px solid {accent}; border-radius: 9px; }}
        QPushButton#imeCandidate {{ padding: 3px 8px; min-height: 20px; font-weight: normal; }}
        QListWidget {{ background: {surface}; alternate-background-color: {tint}; border: 1px solid {stroke};
                       border-radius: 10px; selection-background-color: {selected}; selection-color: {text}; }}
        QListWidget::item {{ padding: 4px 8px; }}
        QTabWidget::pane {{ border: 1px solid {stroke}; border-radius: 12px; background: {bg}; }}
        QTabBar::tab {{ background: {tint}; color: {muted}; border-radius: 8px; margin: 0 4px 4px 0;
                       padding: 9px 12px; }}
        QTabBar::tab:hover {{ background: {hover}; }}
        QTabBar::tab:selected {{ background: {selected}; color: {accent}; }}
        QScrollBar:vertical {{ background: {bg}; width: 11px; margin: 3px; }}
        QScrollBar:horizontal {{ background: {bg}; height: 11px; margin: 3px; }}
        QScrollBar::handle {{ background: {stroke}; border-radius: 2px; min-height: 26px; min-width: 26px; }}
        QScrollBar::handle:hover {{ background: {accent}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0px; height: 0px; }}
    """
    return re.sub(r"font-size: (\d+)px", lambda match: f"font-size: {round(int(match[1]) * scale)}px", rules)
