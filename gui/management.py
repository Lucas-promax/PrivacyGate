"""Overview, upstream route configuration, and per-account harness access."""

from base64 import b64encode
import json
from time import strftime
from urllib.parse import quote

from PySide6.QtCore import QTimer, QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImageIOHandler, QImageReader
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLineEdit,
    QMessageBox, QTabWidget, QVBoxLayout, QWidget,
)

from gateway.resources import check_resources

from .dialogs import PasswordDialog, PolicyDialog, RouteDialog
from .files import export_account, import_account
from .motion import AvatarButton, icon
from .semantic import item_name
from .widgets import (
    LEVELS, MAPPING_MODES, MODES, SelectBox, button, card, date_time, editor, fill_table, label, page, table,
)


# 构造指定路由对应的网关管理接口路径。
def route_path(alias):
    return "/account/routes/" + quote(alias, safe="")


# 获取当前激活的上游路由信息。
def active_route(app):
    return next((route for route in app.routes if route["alias"] == app.active_route), None)


class Overview:
    # 创建网关总览、检测等级选项和本地资源检查区。
    def __init__(self, app):
        self.app = app
        self.view, layout = page("网关总览", "查看本地网关状态，管理当前上游使用的隐私处理策略。")
        hero, box = card(role="hero")
        header = QHBoxLayout()
        header.addWidget(label("本地接入地址", "heroTitle"))
        header.addStretch()
        self.state = label("", "heroBadge")
        header.addWidget(self.state)
        box.addLayout(header)
        address_row = QHBoxLayout()
        address = label(app.gateway.endpoint, "endpoint", wrap=True)
        address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        address_row.addWidget(address, 1)
        copy = button("复制地址", lambda: app.copy(app.gateway.endpoint, "网关地址已复制。"), "heroPrimary")
        copy.setIcon(icon("copy", "#4834a2", 19))
        address_row.addWidget(copy)
        box.addLayout(address_row)
        controls = QHBoxLayout()
        self.detail = label("", "heroText", wrap=True)
        controls.addWidget(self.detail, 1)
        self.service_action = button("启动网关", self.toggle_service, "heroSecondary")
        controls.addWidget(self.service_action)
        box.addLayout(controls)
        layout.addWidget(hero)
        resources, row = card()
        line = QHBoxLayout()
        self.resource_summary = label("", "sectionTitle", wrap=True)
        line.addWidget(self.resource_summary, 1)
        self.recheck = button("重新检查", self.recheck_resources)
        line.addWidget(self.recheck)
        row.addLayout(line)
        self.resource_details = label("", "muted", wrap=True)
        self.resource_details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.resource_details)
        layout.addWidget(resources)
        self.check_resources()

        policy, box = card()
        header = QHBoxLayout()
        header.addWidget(label("隐私处理策略", "sectionTitle"))
        header.addStretch()
        self.active = label("", "badge", wrap=True)
        header.addWidget(self.active)
        box.addLayout(header)
        segments = QHBoxLayout()
        segments.setSpacing(9)
        self.level_group = QButtonGroup(self.view)
        for level, (name, _) in LEVELS.items():
            item = button(name, lambda checked=False, number=level: self.change_level(number), "segment")
            item.setCheckable(True)
            self.level_group.addButton(item, level)
            segments.addWidget(item)
        box.addLayout(segments)
        self.policy_description = label("", "muted", wrap=True)
        box.addWidget(self.policy_description)
        self.semantic_description = label("", "muted", wrap=True)
        box.addWidget(self.semantic_description)
        self.gates = []
        row = QHBoxLayout()
        for gate in ("Gate 1 · 正则", "Gate 2 · 实体", "Gate 3 · 语义"):
            badge = label(gate, "badge")
            self.gates.append((gate, badge))
            row.addWidget(badge)
        row.addStretch()
        box.addLayout(row)
        self.change = button("编辑隐私策略", self.edit_active)
        self.warm = button("预热检测器", self.warm_up)
        row = QHBoxLayout()
        row.addWidget(self.change)
        row.addWidget(self.warm)
        row.addStretch()
        box.addLayout(row)
        layout.addWidget(policy)

        setup, box = card("接入 Harness")
        box.addWidget(label("在客户端填写网关地址和模型名 default，再使用我的账号中生成的接入令牌。", "muted", wrap=True))
        box.addWidget(label("适用协议 · OpenAI 兼容 Chat Completions，支持流式与非流式。在 MiniAgent 侧栏选择「连接 PrivacyGate」即可添加路由。", "muted", wrap=True))
        actions = QHBoxLayout()
        self.account = button("管理接入令牌", lambda: app.navigate("account"), "primary")
        self.routes = button("配置上游路由", lambda: app.navigate("routes"))
        actions.addWidget(self.account)
        actions.addWidget(self.routes)
        actions.addStretch()
        box.addLayout(actions)
        layout.addWidget(setup)
        layout.addStretch()

    # 重新检查本地检测资源。
    def recheck_resources(self):
        self.recheck.setEnabled(False)
        self.recheck.setText("检查中…")
        self.resource_summary.setText("正在检查本地资源…")

        # 执行资源检查并恢复按钮状态。
        def finish():
            try:
                self.check_resources()
                self.resource_summary.setText(self.resource_summary.text() + "  ·  " + strftime("%H:%M:%S"))
                self.app.notice("资源检查完成，详情见网关总览。")
            finally:
                self.recheck.setText("重新检查")
                self.recheck.setEnabled(True)
        QTimer.singleShot(160, self.recheck, finish)

    # 更新本地模型资源检查结果。
    def check_resources(self):
        local = not getattr(self.app.gateway.args, "manual_detectors", False)
        issues = check_resources(local_models=local, desktop=True)
        self.resource_summary.setText(f"资源检查 · {len(issues)} 项需要处理" if issues else
                                      "本地模型和语料文件可读" if local else "语料文件可读 · 模型由外部服务提供")
        self.resource_details.setText("\n\n".join(issues))
        self.resource_details.setVisible(bool(issues))

    # 根据当前账号配置刷新网关概览。
    def update(self):
        status = self.app.gateway.state
        self.state.setText({
            "checking": "正在检查", "starting": "正在启动", "stopping": "正在停止",
            "local": "运行中", "attached": "已连接本机网关", "offline": "未运行",
            "unresponsive": "服务无响应", "failed": "启动失败", "occupied": "端口已占用",
        }[status])
        self.detail.setText(self.app.gateway.detail or "供 Harness 连接的 OpenAI 兼容 API")
        owned = self.app.gateway.owns_process and status in {"local", "unresponsive"}
        self.service_action.setText("停止网关" if owned else "检查连接" if self.app.gateway.args.connect_only
                                    or status in {"attached", "occupied"} else "启动网关")
        self.service_action.setEnabled(status not in {"checking", "starting", "stopping"})
        can_configure = self.app.can_manage
        route = active_route(self.app)
        self.active.setText(f"当前上游 · {route['alias']}" if route else "未配置上游")
        current = route["level"] if route else 0
        # 暂时取消互斥，允许在没有激活路由时清空所有选项。
        self.level_group.setExclusive(False)
        for item in self.level_group.buttons():
            item.setChecked(self.level_group.id(item) == current)
            item.setEnabled(bool(route) and can_configure)
        self.level_group.setExclusive(True)
        self.policy_description.setText(
            f"{LEVELS[current][1]}  {MODES[route['mode']]}" if route else "保存第一条上游后，即可调整检测强度。",
        )
        if current == 3:
            refs = route.get("semantic_refs", [])
            names = [item_name(self.app.semantic_library, key) for key in refs]
            description = "、".join(name for key, name in zip(refs, names) if name != key)
            self.semantic_description.setText(f"语义规则 · {description}" if description else
                                              "语义规则 · 已从规则库选择" if refs else
                                              f"语义规则 · 已保存 {len(route['policies'])} 条原有规则")
        self.semantic_description.setVisible(current == 3)
        for number, (title, badge) in enumerate(self.gates, 1):
            enabled = number <= current
            badge.setText(f"{title} {'已启用' if enabled else '未启用'}")
            role = "successBadge" if enabled else "badge"
            if badge.objectName() != role:
                badge.setObjectName(role)
                badge.style().unpolish(badge)
                badge.style().polish(badge)
        self.change.setEnabled(bool(route) and can_configure)
        self.warm.setEnabled(bool(route) and can_configure and current > 1 and not self.app.warming)
        self.routes.setEnabled(can_configure)
        self.account.setEnabled(self.app.gateway.state in {"local", "attached"})

    # 切换网关服务运行状态。
    def toggle_service(self):
        gateway = self.app.gateway
        if gateway.owns_process:
            gateway.stop()
        elif gateway.args.connect_only or gateway.state in {"attached", "occupied"}:
            gateway.probe()
        else:
            gateway.launch()

    # 编辑当前激活的路由配置。
    def edit_active(self):
        route = active_route(self.app)
        if route:
            self.edit_policy(route, route["level"])

    # 打开当前路由的隐私策略设置。
    def edit_policy(self, route, level):
        dialog = PolicyDialog(self.app, route, level)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.app.reload_routes("隐私策略已更新。")
        dialog.deleteLater()

    # 修改当前路由的检测等级。
    def change_level(self, level):
        route = active_route(self.app)
        self.update()
        if not route:
            return
        if level == 3:
            self.edit_policy(route, level)
        elif route["level"] != level:
            self.app.request("PUT", route_path(route["alias"]), body={"level": level},
                             callback=lambda _: self.app.reload_routes("隐私策略已更新。"))

    # 请求预热所需的本地检测模型。
    def warm_up(self):
        self.app.warming = True
        self.update()

        # 结束预热状态并刷新总览。
        def done():
            self.app.warming = False
            self.update()

        # 根据检测器配置显示预热结果。
        def result(payload):
            if payload.get("detector_models"):
                self.app.notice("预热完成。所选模型将在检测时调用。")
                return
            self.app.notice("所需检测器已就绪。" if payload["auto_detectors"]
                            else "网关使用手动启动的检测器。")

        self.app.request("POST", "/account/warmup", callback=result, settled=done, timeout=130000)


class Routes:
    # 创建上游路由列表及编辑操作。
    def __init__(self, app):
        self.app = app
        self.view, layout = page("上游路由与密钥", "保存多个 OpenAI 兼容上游，为每条路由设置检测策略。")
        actions = QHBoxLayout()
        actions.addWidget(button("新增上游", lambda: self.edit_route(), "primary"))
        actions.addWidget(button("刷新", lambda: app.reload_routes()))
        actions.addStretch()
        layout.addLayout(actions)
        self.listing = QVBoxLayout()
        self.listing.setSpacing(11)
        layout.addLayout(self.listing)
        layout.addStretch()

    # 使用服务端路由数据刷新列表。
    def update(self):
        while self.listing.count():
            widget = self.listing.takeAt(0).widget()
            widget.setParent(None)
            widget.deleteLater()
        if not self.app.routes:
            frame, box = card("还没有上游")
            box.addWidget(label("新增第一条路由后，它会成为 default 使用的上游。", "muted", wrap=True))
            self.listing.addWidget(frame)
        for route in self.app.routes:
            alias = route["alias"]
            current = alias == self.app.active_route
            frame, box = card(role="routeActive" if current else "card")
            heading = QHBoxLayout()
            heading.addWidget(label(alias, "sectionTitle", wrap=True), 1)
            if current:
                heading.addWidget(label("当前上游", "successBadge"))
            else:
                heading.addWidget(button("设为当前", lambda checked=False, name=alias: self.activate(name), "primary"))
            heading.addWidget(button("编辑", lambda checked=False, data=route: self.edit_route(data)))
            heading.addWidget(button("移除", lambda checked=False, name=alias: self.remove(name), "danger"))
            box.addLayout(heading)
            endpoint = label(f"{route['model']}  ·  {route['base_url']}", wrap=True)
            endpoint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            box.addWidget(endpoint)
            key = "Key 已保存" if route["has_api_key"] else "无 Key"
            box.addWidget(label(f"{LEVELS[route['level']][0]}  ·  {MODES[route['mode']]}  ·  {key}", "muted", wrap=True))
            self.listing.addWidget(frame)

    # 打开指定路由的编辑对话框。
    def edit_route(self, route=None):
        dialog = RouteDialog(self.app, route)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.app.reload_routes("上游路由已保存。")
        dialog.deleteLater()

    # 将选中路由设置为当前路由。
    def activate(self, alias):
        self.app.request("POST", "/account/active-route", body={"alias": alias},
                         callback=lambda _: self.app.reload_routes(f"当前上游已切换为 {alias}。"))

    # 删除选中的上游路由。
    def remove(self, alias):
        answer = QMessageBox.question(self.app, "移除上游", f"确认移除 {alias} 和该路由保存的 Key？")
        if answer == QMessageBox.StandardButton.Yes:
            self.app.request("DELETE", route_path(alias),
                             callback=lambda _: self.app.reload_routes("已移除上游路由。"))


class Account:
    # 创建账号资料、隐私策略和接入令牌管理区。
    def __init__(self, app):
        self.app = app
        self.items = []
        self.avatar_busy = False
        self.view, layout = page("我的账号", "管理你的头像、账号档案和 Harness 接入令牌。")
        profile, box = card()
        row = QHBoxLayout()
        row.setSpacing(18)
        self.photo = AvatarButton(84, self.choose_avatar)
        self.photo.setAccessibleName("更换头像")
        self.photo.setToolTip("更换头像")
        row.addWidget(self.photo)
        info = QVBoxLayout()
        info.setSpacing(6)
        self.username = label("", "sectionTitle", wrap=True)
        self.profile = label("", "muted", wrap=True)
        info.addWidget(self.username)
        info.addWidget(self.profile)
        row.addLayout(info, 1)
        box.addLayout(row)
        row = QHBoxLayout()
        self.upload = button("更换头像", self.choose_avatar)
        self.reset = button("恢复默认头像", lambda: self.save_avatar(None))
        row.addWidget(self.upload)
        row.addWidget(self.reset)
        row.addStretch()
        row.addWidget(button("修改密码", self.password))
        row.addWidget(button("切换账号", lambda: app.sign_out(switch=True)))
        row.addWidget(button("退出登录", app.sign_out))
        box.addLayout(row)
        layout.addWidget(profile)
        preferences, box = card("隐私处理设置")
        models = QHBoxLayout()
        self.detector_boxes = {}
        for gate, title, default in (("gate2", "L2 · 实体识别", "UIE · uie-m-base"),
                                     ("gate3", "L3 · 语义检测", "千问 · Qwen3-4B")):
            column = QVBoxLayout()
            column.addWidget(label(title))
            choice = SelectBox()
            choice.setAccessibleName(title)
            choice.addItem(default, "")
            for number, model in enumerate(("deepseek-flash", "gpt-6.2-sol"), 1):
                choice.addItem(f"演示模型 {number}", model)
                choice.setItemData(number, model, Qt.ToolTipRole)
            choice.setEnabled(False)
            self.detector_boxes[gate] = choice
            column.addWidget(choice)
            models.addLayout(column, 1)
        box.addLayout(models)
        box.addWidget(label("测试台和通过网关接入的客户端共用此设置。检测层级由测试台或上游路由决定。", "muted", wrap=True))
        options = QHBoxLayout()
        options.addWidget(label("检测策略"))
        self.gate3_failure = SelectBox()
        self.gate3_failure.addItem("暂停并询问", "manual")
        self.gate3_failure.addItem("智能降级（用户输入优先）", "adaptive")
        self.gate3_failure.addItem("自动跳过 L3", "ignore")
        self.gate3_failure.addItem("对话优先（可能发送原文）", "continue")
        self.gate3_failure.setEnabled(False)
        options.addWidget(self.gate3_failure, 1)
        self.save_gate3 = button("保存设置", self.save_gate3_failure, "primary")
        self.save_gate3.setEnabled(False)
        options.addWidget(self.save_gate3)
        box.addLayout(options)
        box.addWidget(label("智能降级优先检测用户消息，长历史、工具参数或资源不足时只执行 L1，可能漏检姓名和语义隐私。暂停询问与自动跳过仅处理 L3 失败。对话优先可能发送原文。阻断模式仍生效。", "muted", wrap=True))
        layout.addWidget(preferences)
        transfer, box = card("用户数据")
        box.addWidget(label("导出包含配置、头像、审计和会话摘要。加密备份另含路由密钥和持久映射，仅限本机原账号恢复。", "muted", wrap=True))
        row = QHBoxLayout()
        row.addWidget(button("导出数据", lambda: export_account(app, "export")))
        row.addWidget(button("加密备份", lambda: export_account(app, "backup")))
        row.addWidget(button("导入 / 恢复", lambda: import_account(app)))
        row.addStretch()
        box.addLayout(row)
        layout.addWidget(transfer)
        tokens, box = card("Harness 接入令牌")
        box.addWidget(label("为不同客户端分别生成令牌。完整令牌会在创建时显示一次。", "muted", wrap=True))
        actions = QHBoxLayout()
        actions.addWidget(button("生成接入令牌", self.create, "primary"))
        actions.addWidget(button("刷新", self.refresh))
        self.revoke = button("撤销所选令牌", self.revoke_selected, "danger")
        self.revoke.setEnabled(False)
        actions.addWidget(self.revoke)
        actions.addStretch()
        box.addLayout(actions)
        self.table = table(("名称", "创建时间", "令牌 ID"))
        self.table.itemSelectionChanged.connect(
            lambda: self.revoke.setEnabled(self.table.currentRow() >= 0 and bool(self.table.selectedItems())),
        )
        box.addWidget(self.table, 1)
        layout.addWidget(tokens, 1)

    # 打开密码修改对话框。
    def password(self):
        dialog = PasswordDialog(self.app)
        if dialog.exec() == QDialog.Accepted:
            self.app.notice("密码已修改，其他管理端已注销。")
        dialog.deleteLater()

    # 清理账号页面中的私有数据。
    def clear(self):
        self.items = []
        self.avatar_busy = False
        self.username.clear()
        self.profile.clear()
        self.gate3_failure.setCurrentIndex(0)
        for choice in self.detector_boxes.values():
            choice.setCurrentIndex(0)
            choice.setEnabled(False)
        self.gate3_failure.setEnabled(False)
        self.save_gate3.setEnabled(False)
        self.show_avatar()
        self.table.clearSelection()
        fill_table(self.table, [])
        self.revoke.setEnabled(False)

    # 进入账号页面并加载资料。
    def enter(self):
        self.refresh()

    # 刷新当前账号相关信息。
    def refresh(self):
        if not self.app.can_manage:
            return
        self.username.setText(self.app.identity["username"])
        path = f"/admin/profiles/{self.app.identity['profile_id']}"
        self.app.request("GET", path, callback=self.show_profile)
        self.refresh_tokens()

    # 重新获取客户端接入令牌列表。
    def refresh_tokens(self):
        self.app.request("GET", "/account/tokens", callback=self.show_tokens)

    # 更新账号基本信息的展示。
    def show_profile(self, profile):
        self.profile_version = profile["config_version"]
        for gate, choice in self.detector_boxes.items():
            for index in (1, 2):
                model = choice.itemData(index)
                available = model in profile.get("available_detectors", ())
                choice.model().item(index).setEnabled(available)
                choice.setItemData(index, f"{model} · 检测原文会发送至该模型的服务商" if available
                                   else f"请先配置 {model} 路由和密钥", Qt.ToolTipRole)
            choice.setCurrentIndex(choice.findData(profile.get("detector_models", {}).get(gate, "")))
            choice.setEnabled(True)
        mode = MAPPING_MODES[profile["effective_mapping_mode"]]
        self.profile.setText(f"档案 {profile['id']}  ·  映射方式 {mode}")
        self.saved_failure = profile.get("gate3_failure", "manual")
        self.gate3_failure.setCurrentIndex(self.gate3_failure.findData(self.saved_failure))
        self.gate3_failure.setEnabled(True)
        self.save_gate3.setEnabled(True)

    # 保存 Gate 3 失败时的处理策略。
    def save_gate3_failure(self):
        policy = self.gate3_failure.currentData()
        if policy == "continue" and self.saved_failure != policy:
            epoch = self.app.epoch
            answer = QMessageBox.question(
                self.view, "允许检测失败时自动发送原文？",
                "此设置适用于本账号所有客户端的脱敏路由。若所有检测层均失败，网关将直接发送原始请求，"
                "包括历史消息和工具结果，发送前不会再逐次询问。仍要启用对话优先吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if self.app.epoch != epoch:
                return
            if answer != QMessageBox.Yes:
                self.gate3_failure.setCurrentIndex(self.gate3_failure.findData(self.saved_failure))
                return
        path = f"/admin/profiles/{self.app.identity['profile_id']}"
        self.save_gate3.setEnabled(False)

        # 更新已保存的检测模型和失败处理策略。
        def saved(profile):
            self.show_profile(profile)
            self.app.notice("检测模型和策略已保存，下次请求生效。")

        models = {gate: box.currentData() for gate, box in self.detector_boxes.items() if box.currentData()}
        self.app.request("PATCH", path, body={"gate3_failure": policy, "detector_models": models,
                                             "config_version": self.profile_version},
                         callback=saved, settled=lambda: self.save_gate3.setEnabled(True))

    # 更新账号头像展示。
    def show_avatar(self):
        username = self.app.identity["username"] if self.app.identity else ""
        self.photo.set_avatar(username, self.app.avatar)
        changeable = bool(username) and not self.avatar_busy
        self.photo.setEnabled(changeable)
        self.upload.setEnabled(changeable)
        self.reset.setEnabled(changeable and not self.app.avatar.isNull())

    # 选择本地头像文件。
    def choose_avatar(self):
        file, _ = QFileDialog.getOpenFileName(self.app, "选择头像", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if not file:
            return
        reader = QImageReader(file)
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 25_000_000:
            self.app.notice("请选择可读取的图片，尺寸不超过 2500 万像素。", error=True)
            return
        if max(size.width(), size.height()) > 512 and reader.supportsOption(QImageIOHandler.ImageOption.ScaledSize):
            size.scale(512, 512, Qt.AspectRatioMode.KeepAspectRatio)
            reader.setScaledSize(size)
        image = reader.read()
        if image.isNull():
            self.app.notice("这张头像无法读取。", error=True)
            return
        side = min(image.width(), image.height())
        image = image.copy((image.width() - side) // 2, (image.height() - side) // 2, side, side)
        image = image.scaled(192, 192, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        data = QByteArray()
        buffer = QBuffer(data)
        written = buffer.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(buffer, "PNG")
        buffer.close()
        if not written:
            self.app.notice("头像处理失败。", error=True)
            return
        self.save_avatar(b64encode(bytes(data)).decode("ascii"))

    # 将头像数据提交到网关保存。
    def save_avatar(self, image):
        if not self.app.can_manage or self.avatar_busy:
            return
        self.avatar_busy = True
        self.app.avatar_request += 1
        version = self.app.avatar_request
        self.show_avatar()

        # 结束头像上传状态。
        def complete():
            self.avatar_busy = False
            self.show_avatar()

        # 显示新头像或恢复默认头像。
        def saved(payload):
            self.app.show_avatar(payload, version)
            self.app.notice("头像已更新。" if image else "已恢复默认头像。")

        self.app.request("PUT", "/account/avatar", body={"image": image}, callback=saved, settled=complete)

    # 展示账号的接入令牌列表。
    def show_tokens(self, payload):
        items = payload["tokens"]
        if items == self.items:
            return
        self.items = items
        self.table.clearSelection()
        fill_table(self.table, [(item["label"], date_time(item["created_at"]), item["id"]) for item in self.items])

    # 创建新客户端接入令牌。
    def create(self):
        name, accepted = QInputDialog.getText(self.app, "生成接入令牌", "Harness 名称或用途", text="我的客户端")
        if accepted and name.strip():
            self.app.request("POST", "/account/tokens", body={"label": name.strip()}, callback=self.show_secret)

    # 显示新创建的接入令牌。
    def show_secret(self, token):
        self.refresh_tokens()
        credential = {"base_url": self.app.gateway.endpoint, "model": "default", "api_key": token["token"]}
        content = json.dumps({"privacygate": credential}, ensure_ascii=False, indent=2)
        dialog = QDialog(self.app)
        dialog.setWindowTitle("PrivacyGate 接入令牌")
        dialog.setMinimumWidth(640)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)
        layout.addWidget(label("Harness 接入配置", "dialogTitle"))
        layout.addWidget(label("请将接入令牌存入客户端。关闭窗口后无法再次查看完整值。", "muted", wrap=True))
        tabs = QTabWidget()
        generic = QWidget()
        form = QFormLayout(generic)
        form.setContentsMargins(14, 17, 14, 17)
        for title, value in (("Base URL", credential["base_url"]), ("模型", credential["model"]), ("接入令牌", token["token"])):
            field = QLineEdit(value)
            field.setReadOnly(True)
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(button("复制", lambda checked=False, text=value: self.app.copy(text, "已复制。")))
            form.addRow(title, row)
        tabs.addTab(generic, "通用配置")
        example = QWidget()
        example_layout = QVBoxLayout(example)
        example_layout.setContentsMargins(14, 14, 14, 14)
        example_layout.addWidget(label("将 privacygate 条目加入 MiniAgent 的 models 配置。", "muted", wrap=True))
        output = editor(readonly=True, height=190)
        output.setPlainText(content)
        example_layout.addWidget(output)
        example_layout.addWidget(button("复制 MiniAgent 配置", lambda: self.app.copy(content, "接入配置已复制。")))
        tabs.addTab(example, "MiniAgent 示例")
        layout.addWidget(tabs, 1)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(button("完成", dialog.accept, "primary"))
        layout.addLayout(row)
        dialog.exec()
        output.clear()
        dialog.deleteLater()

    # 撤销表格中选定的接入令牌。
    def revoke_selected(self):
        row = self.table.currentRow()
        if not 0 <= row < len(self.items):
            return
        token = self.items[row]
        confirm = QMessageBox(self.app)
        confirm.setWindowTitle("撤销令牌")
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText(f"确认撤销 {token['label']} 的接入权限？")
        confirm.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirm.setDefaultButton(QMessageBox.StandardButton.No)
        if confirm.exec() == QMessageBox.StandardButton.Yes:
            self.app.request("DELETE", "/account/tokens/" + token["id"], callback=lambda _: self.refresh_tokens())
        confirm.deleteLater()
