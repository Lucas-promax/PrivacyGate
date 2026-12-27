"""Account and route forms shared by the desktop pages."""

from urllib.parse import quote

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QSpinBox, QVBoxLayout, QWidget,
)

from .semantic import SelectionDialog, SemanticPicker, item_name
from .widgets import LEVELS, MODES, SelectBox, button, editor, label


# 构建表单文本输入控件。
def edit(placeholder="", text="", *, secret=False):
    field = QLineEdit(text)
    field.setPlaceholderText(placeholder)
    if secret:
        field.setEchoMode(QLineEdit.EchoMode.Password)
    return field


class AuthDialog(QDialog):
    # 创建登录、注册和首次修改密码表单。
    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent
        self.setWindowTitle("PrivacyGate 账号")
        self.setMinimumWidth(490)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 26)
        layout.setSpacing(15)
        self.heading = label("登录 PrivacyGate", "dialogTitle")
        layout.addWidget(self.heading)
        self.initial = None
        self.mode = SelectBox()
        self.mode.addItems(["登录已有账号", "注册新账号"])
        self.username = edit("用户名")
        self.username.setMaxLength(48)
        self.password = edit("输入密码")
        self.confirm = edit("再次输入密码")
        self.confirm_label = QLabel("确认密码")
        self.visibility = button("隐藏密码", self.toggle_password)
        password_row = QHBoxLayout()
        password_row.addWidget(self.password, 1)
        password_row.addWidget(self.visibility)
        for field in (self.password, self.confirm):
            field.setProperty("secretInput", True)
            field.setMaxLength(256)
        form = QFormLayout()
        form.addRow("操作", self.mode)
        form.addRow("用户名", self.username)
        form.addRow("密码", password_row)
        form.addRow(self.confirm_label, self.confirm)
        layout.addLayout(form)
        self.error = label("", "error", wrap=True)
        layout.addWidget(self.error)
        self.controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.submit = self.controls.button(QDialogButtonBox.StandardButton.Ok)
        self.submit.setObjectName("primary")
        self.controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        for control in self.controls.buttons():
            control.setIcon(QIcon())
        self.controls.accepted.connect(self.authenticate)
        self.controls.rejected.connect(self.reject)
        layout.addWidget(self.controls)
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.change_mode()
        self.username.setFocus()

    # 切换密码输入的可见状态。
    def toggle_password(self):
        visible = self.password.echoMode() == QLineEdit.EchoMode.Normal
        mode = QLineEdit.EchoMode.Password if visible else QLineEdit.EchoMode.Normal
        for field in (self.password, self.confirm):
            field.setEchoMode(mode)
        self.visibility.setText("显示密码" if visible else "隐藏密码")

    # 切换登录或注册表单状态。
    def change_mode(self):
        registering = self.mode.currentIndex() == 1
        self.heading.setText("创建 PrivacyGate 账号" if registering else "登录 PrivacyGate")
        self.confirm.setVisible(registering)
        self.confirm_label.setVisible(registering)
        self.submit.setText("注册并登录" if registering else "登录")
        self.error.clear()

    # 校验输入并提交账号认证请求。
    def authenticate(self):
        registering = self.mode.currentIndex() == 1
        username, password = self.username.text().strip(), self.password.text()
        if not username or not password:
            self.error.setText("请输入用户名和密码。")
            return
        if (registering or self.initial is not None) and (len(password) < 8 or password != self.confirm.text()):
            self.error.setText("密码至少 8 个字符，两次输入须一致。")
            return
        self.error.clear()
        self.controls.setEnabled(False)
        if self.initial is None:
            self.app.authenticate(username, password, registering, self.finished_auth)
        else:
            self.app.authenticate(username, self.initial, False, self.finished_auth, new_password=password)

    # 认证请求完成后才允许取消。
    def reject(self):
        if self.controls.isEnabled():
            super().reject()

    # 根据认证响应更新对话框状态。
    def finished_auth(self, error):
        self.controls.setEnabled(True)
        if error == "initial_password":
            self.initial = self.password.text()
            self.heading.setText("首次登录 · 设置新的管理员密码")
            self.mode.setEnabled(False)
            self.username.setEnabled(False)
            self.password.clear()
            self.password.setPlaceholderText("新密码，至少 8 个字符")
            self.password.setEchoMode(QLineEdit.EchoMode.Password)
            self.confirm.setEchoMode(QLineEdit.EchoMode.Password)
            self.visibility.setText("显示密码")
            self.confirm.clear()
            self.confirm.show()
            self.confirm_label.show()
            self.submit.setText("保存并登录")
            self.password.setFocus()
        elif error:
            self.error.setText(error)
        else:
            self.password.clear()
            self.confirm.clear()
            self.accept()


class PasswordDialog(QDialog):
    # 创建密码修改表单。
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.setWindowTitle("修改密码")
        self.setMinimumWidth(430)
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.current = edit("输入当前密码", secret=True)
        self.new = edit("8 至 256 个字符", secret=True)
        self.confirm = edit("再次输入新密码", secret=True)
        for title, field in (("当前密码", self.current), ("新密码", self.new), ("确认密码", self.confirm)):
            field.setMaxLength(256)
            form.addRow(title, field)
        box.addLayout(form)
        box.addWidget(label("修改后其他管理端需重新登录。已有接入令牌继续有效。", "muted", wrap=True))
        self.error = label("", "error", wrap=True)
        box.addWidget(self.error)
        self.save = button("保存新密码", self.submit, "primary")
        box.addWidget(self.save)

    # 提交账号密码修改请求。
    def submit(self):
        old, new = self.current.text(), self.new.text()
        if not old or len(new) < 8 or old == new:
            self.error.setText("请输入当前密码及不同的新密码，新密码至少 8 个字符。")
            return
        if new != self.confirm.text():
            self.error.setText("两次新密码不一致。")
            return
        self.save.setEnabled(False)
        self.app.request("PUT", "/account/password", body={"current_password": old, "new_password": new},
                         callback=lambda _: self.accept(), on_error=self.error.setText,
                         settled=lambda: self.save.setEnabled(True))

    # 密码保存完成后才允许关闭。
    def reject(self):
        if self.save.isEnabled():
            super().reject()


class RouteDialog(QDialog):
    # 创建上游路由表单，按已有配置初始化检测策略和密钥操作。
    def __init__(self, parent, route=None):
        super().__init__(parent)
        self.app = parent
        self.route = route or {}
        advanced = route is not None
        self.setWindowTitle("编辑上游路由" if route else "新增上游路由")
        self.setMinimumWidth(620)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        form = QFormLayout()
        self.alias = edit("例如 deepseek", self.route.get("alias", ""))
        self.alias.setReadOnly(advanced)
        self.alias.setMaxLength(128)
        self.url = edit("https://api.deepseek.com/v1", self.route.get("base_url", ""))
        self.model = edit("例如 deepseek-chat", self.route.get("model", ""))
        self.key_action = SelectBox()
        self.key_action.addItem("保留已保存的 Key" if self.route.get("has_api_key") else "无需 API Key", "keep")
        self.key_action.addItem("设置新 Key", "replace")
        if self.route.get("has_api_key"):
            self.key_action.addItem("清除现有 Key", "clear")
        self.key = edit("上游 API Key", secret=True)
        self.key.setMaxLength(4096)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_action)
        key_row.addWidget(self.key, 1)
        self.key_action.currentIndexChanged.connect(
            lambda: self.key.setEnabled(self.key_action.currentData() == "replace"),
        )
        self.key.setEnabled(False)
        self.level = SelectBox()
        for number, (name, _) in LEVELS.items():
            self.level.addItem(name, number)
        self.level.setCurrentIndex(self.level.findData(self.route.get("level", 1)))
        self.mode = SelectBox()
        for mode, title in MODES.items():
            self.mode.addItem(title, mode)
        self.mode.setCurrentIndex(self.mode.findData(self.route.get("mode", "redact")))
        self.semantic_refs = list(self.route.get("semantic_refs", []))
        self.policy_summary = label("", "muted", wrap=True)
        self.pick_rules = button("选择规则和组", self.select_rules)
        self.policy_row = QWidget()
        policy_layout = QHBoxLayout(self.policy_row)
        policy_layout.setContentsMargins(0, 0, 0, 0)
        policy_layout.addWidget(self.policy_summary, 1)
        policy_layout.addWidget(self.pick_rules)
        self.policies_label = QLabel("语义策略")
        self.tools = QCheckBox("允许模型工具调用")
        self.tools.setChecked(self.route.get("tool_calls", True))
        # Advanced timeouts from existing routes remain untouched when editing other settings.
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 3600)
        self.timeout.setValue(int(self.route.get("timeout", 60)))
        self.timeout.setSuffix(" 秒")
        self.timeout_changed = False
        self.timeout.valueChanged.connect(self.mark_timeout_changed)
        for title, widget in (("路由别名", self.alias), ("上游 Base URL", self.url),
                              ("实际模型名", self.model), ("API Key", key_row),
                              ("检测强度", self.level), ("处理方式", self.mode),
                              (self.policies_label, self.policy_row), ("上游超时", self.timeout), ("工具", self.tools)):
            form.addRow(title, widget)
        outer.addLayout(form)
        self.error = label("", "error", wrap=True)
        outer.addWidget(self.error)
        self.controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.controls.button(QDialogButtonBox.StandardButton.Save).setText("保存路由")
        self.controls.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        self.controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        for control in self.controls.buttons():
            control.setIcon(QIcon())
        self.controls.accepted.connect(self.collect)
        self.controls.rejected.connect(self.reject)
        outer.addWidget(self.controls)
        self.level.currentIndexChanged.connect(self.update_level)
        self.update_level()

    # 记录用户修改路由超时设置的状态。
    def mark_timeout_changed(self):
        self.timeout_changed = True

    # 根据检测等级刷新表单选项。
    def update_level(self):
        enabled = self.level.currentData() == 3
        self.policy_row.setVisible(enabled)
        self.policies_label.setVisible(enabled)
        self.policy_summary.setText("、".join(item_name(self.app.semantic_library, key) for key in self.semantic_refs)
                                    if self.semantic_refs else
                                    "沿用原有规则" if self.route.get("policies") else "请先选择规则")

    # 打开语义规则选择对话框。
    def select_rules(self):
        dialog = SelectionDialog(self, self.app.semantic_library, self.semantic_refs)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.semantic_refs = dialog.selection
            self.update_level()
        dialog.deleteLater()

    # 路由保存完成后才允许关闭。
    def reject(self):
        if self.controls.isEnabled():
            super().reject()

    # 收集并校验路由表单数据。
    def collect(self):
        alias, url, model = self.alias.text().strip(), self.url.text().strip(), self.model.text().strip()
        level, mode = self.level.currentData(), self.mode.currentData()
        if not all((alias, url, model)):
            self.error.setText("请填写别名、上游地址和实际模型名。")
            return
        settings = {"base_url": url, "model": model, "level": level, "mode": mode,
                    "tool_calls": self.tools.isChecked()}
        if not self.route or self.timeout_changed:
            settings["timeout"] = self.timeout.value()
        if level == 3:
            if self.semantic_refs:
                settings["semantic_refs"] = self.semantic_refs
            elif not self.route.get("policies"):
                self.error.setText("等级 3 需要从语义规则库选择规则或组。")
                return
        # 省略密钥字段表示沿用旧值，空字符串表示清除。
        action = self.key_action.currentData()
        if action == "replace":
            if not self.key.text().strip():
                self.error.setText("请输入新 Key，或选择清除。")
                return
            settings["api_key"] = self.key.text().strip()
        elif action == "clear":
            settings["api_key"] = ""
        self.error.clear()
        self.controls.setEnabled(False)

        # 保存成功后清除密钥输入并关闭表单。
        def saved(_):
            self.key.clear()
            self.accept()

        self.app.request("PUT", "/account/routes/" + quote(alias, safe=""), body=settings, callback=saved,
                         settled=lambda: self.controls.setEnabled(True), on_error=self.error.setText)


class PolicyDialog(QDialog):
    """Edit privacy settings without resubmitting upstream connection details."""

    # 创建检测等级和语义策略设置表单。
    def __init__(self, parent, route, level):
        super().__init__(parent)
        self.app = parent
        self.alias = route["alias"]
        self.level = level
        self.setWindowTitle("隐私策略")
        self.setMinimumWidth(565)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(30, 28, 30, 28)
        outer.setSpacing(15)
        title = "L3 语义隐私策略" if level == 3 else "隐私处理策略"
        outer.addWidget(label(title, "dialogTitle"))
        outer.addWidget(label(f"应用到当前路由  {self.alias}", "muted", wrap=True))
        form = QFormLayout()
        self.mode = SelectBox()
        for mode, name in MODES.items():
            self.mode.addItem(name, mode)
        self.mode.setCurrentIndex(self.mode.findData(route["mode"]))
        form.addRow("处理方式", self.mode)
        outer.addLayout(form)
        self.legacy_policies = route["policies"] if not route.get("semantic_refs") else []
        if level == 3:
            self.picker = SemanticPicker(parent.semantic_library, route.get("semantic_refs", []))
            outer.addWidget(label("规则与规则组", "sectionTitle"))
            outer.addWidget(self.picker)
            if self.legacy_policies:
                outer.addWidget(label("保留空选可沿用此路由原先保存的规则。", "muted", wrap=True))
                legacy = editor(readonly=True, height=85)
                legacy.setMaximumHeight(110)
                legacy.setPlainText("\n".join(self.legacy_policies))
                outer.addWidget(legacy)
            elif not self.picker.count():
                outer.addWidget(label("规则库为空，可以先新建规则再回来选择。", "muted", wrap=True))
            outer.addWidget(button("管理语义规则", self.open_library))
        self.error = label("", "error", wrap=True)
        outer.addWidget(self.error)
        self.controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.controls.button(QDialogButtonBox.StandardButton.Save).setText("应用策略")
        self.controls.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        self.controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        for control in self.controls.buttons():
            control.setIcon(QIcon())
        self.controls.accepted.connect(self.save)
        self.controls.rejected.connect(self.reject)
        outer.addWidget(self.controls)

    # 策略保存完成后才允许关闭。
    def reject(self):
        if self.controls.isEnabled():
            super().reject()

    # 打开语义规则库管理界面。
    def open_library(self):
        self.reject()
        self.app.navigate("semantic")

    # 收集并保存当前隐私策略设置。
    def save(self):
        fields = {"level": self.level, "mode": self.mode.currentData()}
        if self.level == 3:
            selected = self.picker.checked()
            if selected:
                fields["semantic_refs"] = selected
            elif not self.legacy_policies:
                self.error.setText("请勾选至少一条规则或一个规则组。")
                return
        self.error.clear()
        self.controls.setEnabled(False)
        self.app.request("PUT", "/account/routes/" + quote(self.alias, safe=""), body=fields,
                         callback=lambda _: self.accept(), settled=lambda: self.controls.setEnabled(True),
                         on_error=self.error.setText)
