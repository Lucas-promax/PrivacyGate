"""Account administration, without access to private profile contents."""
from PySide6.QtWidgets import QHBoxLayout, QMessageBox

from .widgets import button, card, fill_table, label, page, table


class AdminPage:
    # 创建账号管理表格和操作按钮。
    def __init__(self, app):
        self.app = app
        self.members = []
        self.view, layout = page("账号管理", "管理普通账号的访问权限。各账号的密钥、会话和调试内容保持隔离。")
        frame, box = card()
        row = QHBoxLayout()
        self.count = label("", "sectionTitle")
        row.addWidget(self.count, 1)
        row.addWidget(button("刷新", self.enter))
        box.addLayout(row)
        self.grid = table(("用户名", "角色", "状态", "接入令牌数"))
        self.grid.setMinimumHeight(280)
        self.grid.itemSelectionChanged.connect(self.update)
        box.addWidget(self.grid)
        actions = QHBoxLayout()
        self.toggle = button("停用账号", self.change)
        self.revoke = button("撤销接入令牌", lambda: self.change(revoke=True))
        actions.addWidget(self.toggle)
        actions.addWidget(self.revoke)
        actions.addStretch()
        box.addLayout(actions)
        box.addWidget(label("停用将注销该账号并撤销其所有令牌。重新启用后需重新登录和创建接入令牌。", "muted", wrap=True))
        layout.addWidget(frame)
        layout.addStretch()
        self.clear()

    # 清空管理员页面中的账号数据。
    def clear(self):
        self.members = []
        fill_table(self.grid, [])
        self.count.setText("账号列表")
        self.update()

    # 加载管理员页面所需的成员信息。
    def enter(self):
        # 显示成员状态和接入令牌数量。
        def loaded(data):
            self.members = data["accounts"]
            self.grid.clearSelection()
            fill_table(self.grid, [(m["username"], "管理员" if m["is_admin"] else "普通用户",
                                    "已停用" if m["disabled"] else "正常", m["harness_tokens"]) for m in self.members])
            self.count.setText(f"共 {len(self.members)} 个账号")
            self.update()

        self.app.request("GET", "/admin/accounts", callback=loaded)

    # 获取表格中当前选中的账号。
    def selected(self):
        rows = self.grid.selectionModel().selectedRows()
        if rows and rows[0].row() < len(self.members):
            return self.members[rows[0].row()]

    # 使用服务端返回的数据刷新成员列表。
    def update(self):
        member = self.selected()
        allowed = bool(member and not member["is_admin"])
        self.toggle.setEnabled(allowed)
        self.toggle.setText("启用账号" if member and member["disabled"] else "停用账号")
        self.revoke.setEnabled(allowed and bool(member["harness_tokens"]))

    # 提交指定成员的管理操作。
    def change(self, checked=False, *, revoke=False):
        member = self.selected()
        if not member or member["is_admin"]:
            return
        action = "revoke" if revoke else "enable" if member["disabled"] else "disable"
        effects = {"revoke": "撤销全部接入令牌，客户端将需要新令牌", "enable": "恢复登录权限",
                   "disable": "停用账号，注销登录并撤销全部接入令牌"}
        if QMessageBox.question(self.view, "确认账号操作", f"对 {member['username']} {effects[action]}？",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.app.request("POST", "/admin/accounts", body={"username": member["username"], "action": action},
                             callback=lambda _: self.enter())
