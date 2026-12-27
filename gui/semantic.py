"""Native semantic rule library, group editor, and shared rule selection."""

from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QTabWidget, QVBoxLayout, QWidget,
)

from .widgets import button, card, editor, label, page


SEMANTIC_PATH = "/account/semantic"


# 获取语义规则或规则组的展示名称。
def item_name(library, key):
    for kind in ("rules", "groups"):
        if key in library[kind]:
            return library[kind][key]["name"]
    return key


class SemanticPicker(QListWidget):
    """Use checked rows for selections across both kinds of library entries."""

    # 按预选顺序创建可勾选的规则列表。
    def __init__(self, library, selected=(), *, groups=True):
        super().__init__()
        self.setMinimumHeight(185)
        self.setAlternatingRowColors(True)
        ordered = {key: None for key in (*selected, *library["rules"], *(library["groups"] if groups else ()))}
        for key in ordered:
            rule = library["rules"].get(key)
            group = library["groups"].get(key) if groups else None
            if rule is None and group is None:
                continue
            data = rule or group
            prefix = ("规则组" if group else "单条规则") + " · " if groups else ""
            count = f"  （{len(group['rule_ids'])} 条）" if group else ""
            row = QListWidgetItem(prefix + data["name"] + count)
            row.setData(Qt.ItemDataRole.UserRole, key)
            row.setSizeHint(QSize(0, 39))
            details = "、".join(item_name(library, rule_id) for rule_id in group["rule_ids"]) if group else data["text"]
            row.setToolTip(f"<span>{escape(details)}</span>")
            row.setCheckState(Qt.CheckState.Checked if key in selected else Qt.CheckState.Unchecked)
            self.addItem(row)

    # 返回当前选中的规则引用。
    def checked(self):
        return [self.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.count())
                if self.item(row).checkState() == Qt.CheckState.Checked]

    # 调整所选规则的执行顺序。
    def move_current(self, delta):
        row = self.currentRow()
        if row >= 0 and 0 <= row + delta < self.count():
            self.insertItem(row + delta, self.takeItem(row))
            self.setCurrentRow(row + delta)


# 构建规则编辑对话框的操作按钮。
def dialog_buttons(save_text, save, cancel):
    controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    save_button = controls.button(QDialogButtonBox.StandardButton.Save)
    save_button.setText(save_text)
    save_button.setObjectName("primary")
    controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    for control in controls.buttons():
        control.setIcon(QIcon())
    controls.accepted.connect(save)
    controls.rejected.connect(cancel)
    return controls


class SelectionDialog(QDialog):
    # 创建语义规则和规则组选择窗口。
    def __init__(self, parent, library, selected):
        super().__init__(parent)
        self.setWindowTitle("选择语义规则")
        self.setMinimumWidth(570)
        self.selection = selected
        layout = QVBoxLayout(self)
        layout.setContentsMargins(27, 24, 27, 24)
        layout.addWidget(label("选择语义规则", "dialogTitle"))
        self.picker = SemanticPicker(library, selected)
        layout.addWidget(self.picker)
        self.error = label("" if self.picker.count() else "请先在左侧「语义规则」创建规则。", "error", wrap=True)
        layout.addWidget(self.error)
        layout.addWidget(dialog_buttons("确认选择", self.choose, self.reject))

    # 返回用户确认选择的规则引用。
    def choose(self):
        selected = self.picker.checked()
        if not selected:
            self.error.setText("请勾选至少一条规则或一个规则组。")
            return
        self.selection = selected
        self.accept()


class EntryDialog(QDialog):
    # 根据条目类型创建规则文本或规则组成员编辑表单。
    def __init__(self, parent, kind, key, data):
        super().__init__(parent)
        self.app = parent
        self.kind, self.key = kind, key
        group = kind == "groups"
        title = ("编辑" if key else "新建") + ("规则组" if group else "语义规则")
        self.setWindowTitle(title)
        self.setMinimumWidth(590)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 25, 28, 25)
        layout.setSpacing(13)
        layout.addWidget(label(title, "dialogTitle"))
        self.name = QLineEdit(data.get("name", ""))
        self.name.setPlaceholderText("例如 项目机密" if group else "例如 隐藏内部项目代号")
        self.name.setMaxLength(80)
        layout.addWidget(label("名称"))
        layout.addWidget(self.name)
        if group:
            layout.addWidget(label("勾选组内的规则，顺序可用下方按钮调整。", "muted", wrap=True))
            self.picker = SemanticPicker(parent.semantic_library, data.get("rule_ids", ()), groups=False)
            layout.addWidget(self.picker)
            row = QHBoxLayout()
            row.addWidget(button("上移", lambda: self.picker.move_current(-1)))
            row.addWidget(button("下移", lambda: self.picker.move_current(1)))
            row.addStretch()
            layout.addLayout(row)
        else:
            layout.addWidget(label("规则指令"))
            self.text = editor("例如 将未公开的项目代号及可推断项目身份的细节改成通用描述。", height=160)
            self.text.setPlainText(data.get("text", ""))
            layout.addWidget(self.text)
        self.error = label("", "error", wrap=True)
        layout.addWidget(self.error)
        self.controls = dialog_buttons("保存", self.save, self.reject)
        layout.addWidget(self.controls)
        self.name.setFocus()

    # 保存请求完成后才允许取消。
    def reject(self):
        if self.controls.isEnabled():
            super().reject()

    # 收集并提交语义规则或规则组表单数据。
    def save(self):
        name = self.name.text().strip()
        group = self.kind == "groups"
        content = self.picker.checked() if group else self.text.toPlainText().strip()
        if not name or not content:
            self.error.setText("请填写名称，并勾选至少一条规则。" if group else "请填写名称和规则指令。")
            return
        self.controls.setEnabled(False)
        path = f"{SEMANTIC_PATH}/{self.kind}"
        if self.key:
            path += f"/{self.key}"

        # 用服务端返回的规则库刷新页面并关闭表单。
        def saved(payload):
            self.app.set_semantic_library(payload)
            self.accept()

        self.app.request("PUT" if self.key else "POST", path,
                         body={"name": name, "rule_ids" if group else "text": content},
                         callback=saved, settled=lambda: self.controls.setEnabled(True), on_error=self.error.setText)


class SemanticPage:
    # 创建语义规则库管理页面。
    def __init__(self, app):
        self.app = app
        self.view, layout = page("语义规则", "按条管理 Gate 3 的规则，把常用组合保存成规则组。")
        self.tabs = QTabWidget()
        self.panels = {}
        self.tabs.addTab(self.make_tab("rules", "单条规则"), "单条规则")
        self.tabs.addTab(self.make_tab("groups", "规则组"), "规则组")
        layout.addWidget(self.tabs, 1)

    # 构建规则库中指定类别的列表页。
    def make_tab(self, kind, title):
        pane = QWidget()
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(12, 12, 12, 12)
        item_card, body = card()
        row = QHBoxLayout()
        row.addWidget(label(title, "sectionTitle"), 1)
        add = button("新建规则" if kind == "rules" else "新建规则组",
                     lambda: self.edit(kind), "primary")
        row.addWidget(add)
        body.addLayout(row)
        panels = QHBoxLayout()
        panels.setSpacing(18)
        listing = QListWidget()
        listing.setMinimumWidth(200)
        listing.itemSelectionChanged.connect(lambda: self.show_entry(kind))
        listing.itemDoubleClicked.connect(lambda _: self.edit(kind, self.selected(kind)))
        panels.addWidget(listing, 1)
        viewer = QVBoxLayout()
        heading = label("", "muted", wrap=True)
        viewer.addWidget(heading)
        detail = editor(readonly=True, height=200)
        viewer.addWidget(detail, 1)
        actions = QHBoxLayout()
        edit = button("编辑", lambda: self.edit(kind, self.selected(kind)))
        remove = button("删除", lambda: self.delete(kind), "danger")
        actions.addWidget(edit)
        actions.addWidget(remove)
        actions.addStretch()
        viewer.addLayout(actions)
        panels.addLayout(viewer, 2)
        body.addLayout(panels, 1)
        layout.addWidget(item_card, 1)
        self.panels[kind] = (listing, heading, detail, edit, remove, add)
        self.show_entry(kind)
        return pane

    # 获取当前选中的规则条目。
    def selected(self, kind):
        listing = self.panels[kind][0]
        item = listing.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    # 使用新的规则库数据刷新页面。
    def update(self):
        for kind, (listing, _, _, _, _, add) in self.panels.items():
            previous = self.selected(kind)
            # 重建列表时暂停选中信号，恢复选中项后再统一刷新详情。
            listing.blockSignals(True)
            listing.clear()
            for key, entry in self.app.semantic_library[kind].items():
                item = QListWidgetItem(entry["name"])
                item.setSizeHint(QSize(0, 42))
                item.setData(Qt.ItemDataRole.UserRole, key)
                listing.addItem(item)
                if key == previous:
                    listing.setCurrentItem(item)
            if listing.currentRow() < 0 and listing.count():
                listing.setCurrentRow(0)
            listing.blockSignals(False)
            add.setEnabled(kind == "rules" or bool(self.app.semantic_library["rules"]))
            self.show_entry(kind)

    # 展示选中规则条目的详情。
    def show_entry(self, kind):
        _, heading, detail, edit, remove, _ = self.panels[kind]
        key = self.selected(kind)
        entry = self.app.semantic_library[kind].get(key)
        edit.setEnabled(bool(entry))
        remove.setEnabled(bool(entry))
        if not entry:
            heading.setText("还没有语义规则。" if kind == "rules" else "从单条规则组合出常用规则组。")
            detail.clear()
            return
        heading.setText(entry["name"])
        detail.setPlainText(entry["text"] if kind == "rules" else "\n\n".join(
            f"{index}. {item_name(self.app.semantic_library, rule)}\n{self.app.semantic_library['rules'][rule]['text']}"
            for index, rule in enumerate(entry["rule_ids"], 1)
        ))

    # 打开语义规则编辑窗口。
    def edit(self, kind, key=None):
        dialog = EntryDialog(self.app, kind, key, self.app.semantic_library[kind].get(key, {}))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.app.notice("语义规则库已更新。")
        dialog.deleteLater()

    # 删除选中的语义规则或规则组。
    def delete(self, kind):
        key = self.selected(kind)
        if not key:
            return
        confirm = QMessageBox(self.app)
        confirm.setWindowTitle("删除语义条目")
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText(f"删除「{item_name(self.app.semantic_library, key)}」？")
        confirm.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirm.setDefaultButton(QMessageBox.StandardButton.No)
        if confirm.exec() == QMessageBox.StandardButton.Yes:
            self.app.request("DELETE", f"{SEMANTIC_PATH}/{kind}/{key}",
                             callback=self.app.set_semantic_library)
        confirm.deleteLater()
