"""Native desktop window and account-scoped view state."""

from base64 import b64decode

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QHBoxLayout, QMainWindow, QScrollArea, QVBoxLayout, QWidget,
)

from .workbench import Workbench
from .admin import AdminPage
from .scanner import Scanner
from .client import DesktopGateway, READY
from .dialogs import AuthDialog
from .inspection import DebugPage, Preview, ReviewDialog
from .management import Account, Overview, Routes
from .motion import AvatarButton, NavButton, SlideStack, icon
from .pinyin_input import PinyinInput
from .semantic import SEMANTIC_PATH, SemanticPage
from .widgets import PageViewport, button, label, stylesheet


ERRORS = {
    "storage_error": "本地数据读写失败，请检查数据目录权限和剩余空间。",
    "invalid_login": "用户名或密码不正确。",
    "username_taken": "这个用户名已注册。",
    "detector_unavailable": "检测器未就绪，请检查模型设置和运行日志。",
    "preview_not_found": "测试映射已过期，请重新运行出站检测。",
    "debug_trace_not_found": "这条请求没有可用的原文抓取。",
    "gate3_error": "语义检测失败，请检查 Gate 3 服务。",
    "invalid_detector_model": "请检查检测模型对应的上游与密钥。移除正在使用的模型前，请先在我的账号切换检测模型。",
    "invalid_rewrite": "语义改写未通过安全校验，网关已停止外发。",
    "semantic_entry_not_found": "这条语义规则或规则组已不存在。",
    "semantic_in_use": "该条目正在被上游路由或规则组使用。请先取消引用。",
    "profile_changed": "配置已被其他操作更新，请刷新后重试。",
}


# 将网络错误或响应转换为界面提示文本。
def error_text(status, payload):
    if not status:
        return "网关连接中断或请求超时。"
    error = (payload or {}).get("error", {}) if isinstance(payload, dict) else {}
    return ERRORS.get(error.get("code"), error.get("message") or f"网关返回 HTTP {status}。")


class MainWindow(QMainWindow):
    # 创建主窗口和各功能页面，初始化网关连接、账号状态和定时刷新任务。
    def __init__(self, args):
        super().__init__()
        self.setWindowTitle("PrivacyGate · 本地隐私网关")
        screen = QApplication.primaryScreen().availableGeometry()
        self.setMinimumSize(970, 640)
        self.resize(min(1540, screen.width() - 48), min(1030, screen.height() - 58))
        self.gateway = DesktopGateway(args, self)
        self.identity = None
        self.avatar = QPixmap()
        self.avatar_request = 0
        self.epoch = 0
        self.route_revision = 0
        self.routes_loaded = False
        self.routes = []
        self.active_route = None
        self.semantic_library = {"rules": {}, "groups": {}}
        self.semantic_revision = 0
        self.current_page = "overview"
        self.dark = False
        self.warming = False
        self.signing_out = False
        self.closing = False
        self.close_ready = False
        self.maximized_before_fullscreen = False
        self.scale = 1.0

        root = QWidget()
        root.setObjectName("shell")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        side = QWidget()
        self.sidebar = side
        side.setObjectName("sidebar")
        side.setFixedWidth(252)
        sidebar = QVBoxLayout(side)
        sidebar.setContentsMargins(17, 24, 17, 20)
        sidebar.setSpacing(5)
        mark_row = QHBoxLayout()
        mark_row.setContentsMargins(8, 0, 0, 0)
        mark_row.setSpacing(12)
        self.mark = label("", "brandMark")
        self.mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mark.setFixedSize(45, 45)
        mark_row.addWidget(self.mark)
        self.wordmark = label("PrivacyGate", "wordmark")
        mark_row.addWidget(self.wordmark, 1)
        sidebar.addLayout(mark_row)
        sidebar.addSpacing(32)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(side)
        self.side_scroll = scroll
        layout.addWidget(scroll)

        main = QVBoxLayout()
        main.setSpacing(0)
        top = QWidget()
        self.topbar = top
        top.setObjectName("topbar")
        topbar = QHBoxLayout(top)
        topbar.setContentsMargins(36, 11, 29, 11)
        topbar.setSpacing(12)
        self.top_status = label("正在连接本地网关", "badge")
        topbar.addWidget(self.top_status)
        topbar.addStretch()
        qt_app = QApplication.instance()
        if not hasattr(qt_app, "privacygate_input"):
            qt_app.privacygate_input = PinyinInput(qt_app)
        self.pinyin = qt_app.privacygate_input
        self.pinyin.unavailable.connect(self.pinyin_error)
        self.input_mode = button("", self.pinyin.toggle, "tool")
        self.input_mode.setMinimumWidth(54)
        self.pinyin.mode_changed.connect(self.update_input_mode)
        self.update_input_mode()
        self.theme = button("", self.toggle_theme, "tool")
        self.fullscreen = button("", self.toggle_fullscreen, "tool")
        self.setup_tool_button(self.theme)
        self.setup_tool_button(self.fullscreen)
        self.auth = AvatarButton(48, self.open_account)
        self.login_label = button("登录 / 注册", self.open_account)
        topbar.addWidget(self.input_mode)
        topbar.addWidget(self.theme)
        topbar.addWidget(self.fullscreen)
        topbar.addWidget(self.login_label)
        topbar.addWidget(self.auth)
        main.addWidget(top)
        self.stack = SlideStack()
        main.addWidget(self.stack, 1)
        layout.addLayout(main, 1)

        self.banner = label("", "muted", wrap=True)
        self.banner.setParent(root)
        self.banner.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.banner.hide()
        self.banner_timer = QTimer(self, interval=5200, singleShot=True)
        self.banner_timer.timeout.connect(self.banner.hide)

        self.fullscreen_shortcut = QShortcut(QKeySequence("F11"), self)
        self.fullscreen_shortcut.activated.connect(self.toggle_fullscreen)
        self.escape = QShortcut(QKeySequence("Escape"), self)
        self.escape.activated.connect(self.leave_fullscreen)
        self.escape.setEnabled(False)
        self.scale_timer = QTimer(self, interval=90, singleShot=True)
        self.scale_timer.timeout.connect(self.update_ui_scale)

        self.overview = Overview(self)
        self.route_page = Routes(self)
        self.semantic_page = SemanticPage(self)
        self.admin = AdminPage(self)
        self.scanner = Scanner(self)
        self.preview = Preview(self)
        self.debug_page = DebugPage(self)
        self.review_dialog = None
        self.review_polling = False
        self.review_timer = QTimer(self, interval=1500)
        self.review_timer.timeout.connect(self.poll_reviews)
        self.review_timer.start()
        self.account = Account(self)
        self.workbench = Workbench(self)
        self.pages = {}
        self.nav = {}
        self.navigation = QButtonGroup(self)
        for key, name, view in (
            ("overview", "网关总览", self.overview.view),
            ("routes", "上游路由", self.route_page.view),
            ("semantic", "语义规则", self.semantic_page.view),
            *self.workbench.views,
            ("preview", "双向测试台", self.preview.view),
            ("scan", "仓库静态扫描", self.scanner.view),
            ("admin", "账号管理", self.admin.view),
            ("debug", "Debug 调试台", self.debug_page.view),
            ("logs", "运行日志", self.workbench.logs),
            ("account", "我的账号", self.account.view),
        ):
            if key == "account":
                sidebar.addStretch()
            item = NavButton(name, key, lambda checked=False, page_key=key: self.navigate(page_key))
            self.navigation.addButton(item)
            sidebar.addWidget(item)
            self.nav[key] = item
            self.pages[key] = view if key == "agent" else PageViewport(view)
            self.stack.addWidget(self.pages[key])
        self.nav["overview"].setChecked(True)
        self.stack.setCurrentWidget(self.pages["overview"])
        self.gateway.state_changed.connect(self.on_gateway_state)
        self.semantic_page.update()
        self.on_gateway_state(self.gateway.state)
        self.apply_theme()
        QTimer.singleShot(0, self.gateway.begin)

    # 判断当前账号是否具有管理权限。
    @property
    def can_manage(self):
        return self.identity is not None and self.gateway.state in READY and not self.signing_out

    # 根据选定主题更新应用样式。
    def apply_theme(self):
        self.setProperty("privacygateDark", self.dark)
        self.setStyleSheet(stylesheet(self.dark, self.scale))
        width = self.wordmark.sizeHint().width() + self.mark.width() + 66
        self.sidebar.setFixedWidth(max(width, round(252 * (1 + (self.scale - 1) * 0.55))))
        self.side_scroll.setFixedWidth(self.sidebar.width()+12)
        colour = "#261c43" if self.dark else "#ffffff"
        self.mark.setPixmap(icon("shield", colour, 26).pixmap(QSize(26, 26)))
        for item in self.nav.values():
            item.dark = self.dark
            item.text_size = round(16 * self.scale)
            item.setMinimumHeight(round(43 * self.scale))
            item.update()
        self.update_window_tools()

    # 显示拼音输入组件的异常提示。
    def pinyin_error(self):
        self.notice("无法读取拼音词库，请改用系统输入法。", error=True)

    # 刷新当前输入法状态。
    def update_input_mode(self):
        self.input_mode.setText(("中" if self.pinyin.chinese else "英") if self.pinyin.local else "系统")
        self.input_mode.setToolTip("单按 Shift 切换中英文，数字或鼠标选词，- / = 翻页。"
                                   if self.pinyin.local else "当前使用系统输入法。点击切换到内置拼音，再次点击恢复系统输入法。")

    # 切换应用的深浅色主题。
    def toggle_theme(self):
        self.dark = not self.dark
        self.apply_theme()

    # 统一窗口工具按钮和图标尺寸。
    @staticmethod
    def setup_tool_button(widget):
        widget.setFixedSize(44, 44)
        widget.setIconSize(QSize(22, 22))

    # 刷新窗口控制按钮状态。
    def update_window_tools(self):
        tone = "#ddd5ff" if self.dark else "#564595"
        controls = (
            (self.theme, "sun" if self.dark else "moon", "浅色主题" if self.dark else "深色主题"),
            (self.fullscreen, "restore" if self.isFullScreen() else "fullscreen",
             "退出全屏（Esc）" if self.isFullScreen() else "进入全屏（F11）"),
        )
        for widget, glyph, title in controls:
            widget.setIcon(icon(glyph, tone))
            widget.setToolTip(title)
            widget.setAccessibleName(title)

    # 切换全屏显示状态。
    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.leave_fullscreen()
        else:
            self.maximized_before_fullscreen = self.isMaximized()
            self.setWindowState(self.windowState() | Qt.WindowState.WindowFullScreen)

    # 退出全屏显示。
    def leave_fullscreen(self):
        if self.isFullScreen():
            if self.maximized_before_fullscreen:
                self.showMaximized()
            else:
                self.showNormal()

    # 窗口状态改变时同步全屏快捷键和按钮。
    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "escape"):
            self.escape.setEnabled(self.isFullScreen())
            self.update_window_tools()

    # 全屏时按 Esc 返回普通窗口。
    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.leave_fullscreen()
            event.accept()
        else:
            super().keyPressEvent(event)

    # 窗口缩放时更新界面比例和提示位置。
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "scale_timer"):
            self.scale_timer.start()
        if hasattr(self, "banner") and self.banner.isVisible():
            self.position_notice()

    # 根据窗口尺寸调整界面缩放。
    def update_ui_scale(self):
        size = self.size()
        scale = 1.25 if size.width() >= 2250 and size.height() >= 1220 else (
            1.125 if size.width() >= 1650 and size.height() >= 900 else 1.0
        )
        if self.scale != scale:
            self.scale = scale
            self.apply_theme()
            if self.banner.isVisible():
                self.position_notice()

    # 将提示框定位到窗口右下角。
    def position_notice(self):
        width = min(465, max(300, self.stack.width() - 44))
        height = max(44, self.banner.heightForWidth(width))
        area = self.centralWidget().rect()
        self.banner.setGeometry(area.width() - width - 30, area.height() - height - 26, width, height)

    # 在界面显示短时提示消息。
    def notice(self, text, *, error=False):
        self.banner.setObjectName("toastError" if error else "toast")
        self.banner.style().unpolish(self.banner)
        self.banner.style().polish(self.banner)
        self.banner.setText(text)
        self.position_notice()
        self.banner.show()
        self.banner.raise_()
        self.banner_timer.start()

    # 将指定文本复制到剪贴板。
    def copy(self, content, message):
        QApplication.clipboard().setText(content)
        self.notice(message)

    # 根据网关运行状态刷新界面。
    def on_gateway_state(self, status):
        if self.closing:
            if not self.gateway.owns_process:
                self.finish_close()
            return
        ready = status in READY
        self.auth.setEnabled(ready and not self.signing_out)
        self.top_status.setText("●  本地网关运行中" if ready else "○  本地网关未就绪")
        self.top_status.setObjectName("successBadge" if ready else "badge")
        self.top_status.style().unpolish(self.top_status)
        self.top_status.style().polish(self.top_status)
        self.update_navigation()
        self.overview.update()
        if ready and self.identity:
            self.reload_routes()
            self.load_semantic()
        elif not ready:
            self.debug_page.clear()
            self.preview.clear_result()
            if self.current_page != "agent":
                self.navigate("overview")

    # 根据账号和服务状态更新导航项。
    def update_navigation(self):
        ready = self.gateway.state in READY and not self.signing_out
        for key, item in self.nav.items():
            item.setEnabled(key in ("overview", "agent") or self.can_manage or (key == "account" and ready))
        self.nav["admin"].setVisible(bool(self.identity and self.identity.get("is_admin")))
        self.login_label.setVisible(self.identity is None)
        self.login_label.setEnabled(ready)
        username = self.identity["username"] if self.identity else ""
        self.auth.setToolTip(f"我的账号 · {username}" if username else "登录 / 注册")
        self.auth.set_avatar(username, self.avatar)

    # 切换到指定功能页面。
    def navigate(self, key):
        if key == "admin" and not (self.identity and self.identity.get("is_admin")):
            return
        if key not in ("overview", "agent") and not self.can_manage:
            self.nav[self.current_page].setChecked(True)
            if key == "account" and self.identity is None:
                self.open_account()
            return
        if self.current_page == key:
            return
        self.current_page = key
        self.side_scroll.setVisible(key != "agent")
        self.topbar.setVisible(key != "agent")
        self.nav[key].setChecked(True)
        self.stack.show_page(self.pages[key])
        self.workbench.enter(key)
        if key == "admin":
            self.admin.enter()
        elif key == "debug":
            self.debug_page.enter()
        elif key == "account":
            self.account.enter()
        elif key == "routes":
            self.reload_routes()
        elif key in {"semantic", "preview"}:
            self.load_semantic()

    # 打开账号相关界面。
    def open_account(self, *_):
        if self.identity:
            self.navigate("account")
        elif self.gateway.state in READY:
            dialog = AuthDialog(self)
            dialog.exec()
            dialog.deleteLater()
            if self.identity:
                self.navigate("account")

    # 处理账号登录后的状态初始化。
    def authenticate(self, username, password, registering, callback, new_password=None):
        if self.gateway.state not in READY:
            callback("请先启动网关。")
            return
        credentials = {"username": username, "password": password}

        if new_password is not None:
            credentials["new_password"] = new_password

        # 处理登录结果，成功后加载账号配置和页面数据。
        def logged_in(status, payload, _):
            if status == 403 and isinstance(payload, dict) and payload.get("error", {}).get("code") == "initial_password":
                callback("initial_password")
                return
            if status == 200 and isinstance(payload, dict) and "profile_id" in payload:
                self.identity = payload
                self.epoch += 1
                self.update_navigation()
                self.overview.update()
                self.reload_routes()
                self.load_semantic()
                self.load_avatar()
                callback("")
                self.notice(f"已登录 {self.identity['username']}。")
            else:
                callback(error_text(status, payload))

        # 注册成功后自动登录。
        def registered(status, payload, _):
            if status == 201:
                self.gateway.request("POST", "/auth/login", logged_in, body=credentials)
            else:
                callback(error_text(status, payload))

        if registering:
            self.gateway.request("POST", "/auth/register", registered, body=credentials)
        else:
            self.gateway.request("POST", "/auth/login", logged_in, body=credentials)

    # 定期查询当前账号待人工确认的请求。
    def poll_reviews(self):
        if not self.can_manage or self.closing or self.review_polling:
            return
        self.review_polling = True
        token = self.identity["token"]

        # 同步待确认请求，关闭已失效的确认框或展示下一条请求。
        def received(status, payload, _):
            self.review_polling = False
            if status == 401 and self.can_manage and self.identity["token"] == token:
                self.clear_account()
                self.notice("登录已失效，请重新登录。", error=True)
                return
            if (not self.can_manage or self.closing or self.identity["token"] != token
                    or status != 200 or not isinstance(payload, dict)):
                return
            reviews = payload.get("reviews", [])
            if self.review_dialog is not None:
                if self.review_dialog.isEnabled() and all(item["request_id"] != self.review_dialog.request_id for item in reviews):
                    self.review_dialog.done(0)
                return
            if reviews:
                dialog = ReviewDialog(self, reviews[0])
                self.review_dialog = dialog
                dialog.finished.connect(self.close_review)
                dialog.open()

        self.gateway.request("GET", "/account/reviews", received, token=token, timeout=4000)

    # 关闭当前人工确认对话框。
    def close_review(self):
        dialog = self.review_dialog
        self.review_dialog = None
        dialog.deleteLater()

    # 使用当前账号令牌发起管理请求。
    # 响应到达时检查登录状态和连接，按 HTTP 状态调用对应回调。
    def request(self, method, path, *, callback=None, body=None, settled=None, timeout=15000, allow=(), on_error=None):
        report = on_error or (lambda message: self.notice(message, error=True))
        if not self.can_manage:
            if settled:
                settled()
            report("请先连接网关并登录。")
            return
        epoch = self.epoch

        # 核对登录状态，处理过期令牌并分发成功或失败回调。
        def done(status, payload, _):
            if self.closing:
                return
            # 登录状态变化后，旧请求的响应不能更新新账号的界面。
            if epoch != self.epoch:
                if on_error:
                    if settled:
                        settled()
                    on_error("账号已退出，请重新登录。")
                return
            if settled:
                settled()
            if not self.can_manage:
                if on_error:
                    on_error("网关连接已中断。")
                return
            if status == 401:
                self.clear_account()
                report("登录已过期，请重新登录。")
            elif ((200 <= status < 300) or status in allow) and isinstance(payload, dict):
                if callback:
                    callback(payload)
            else:
                report(error_text(status, payload))

        self.gateway.request(method, path, done, body=body, token=self.identity["token"], timeout=timeout)

    # 请求当前账号的头像数据。
    def load_avatar(self):
        version = self.avatar_request
        self.request("GET", "/account/avatar", callback=lambda payload: self.show_avatar(payload, version),
                     allow=(404,))

    # 将头像数据显示到界面。
    def show_avatar(self, payload, version):
        if version != self.avatar_request or self.identity is None:
            return
        photo = QPixmap()
        if payload.get("image"):
            try:
                photo.loadFromData(b64decode(payload["image"], validate=True), "PNG")
            except (TypeError, ValueError):
                pass
        self.avatar = photo
        self.update_navigation()
        self.account.show_avatar()

    # 重新获取账号的路由配置。
    def reload_routes(self, message=""):
        if not self.can_manage:
            return
        self.route_revision += 1
        revision = self.route_revision

        # 只应用最新的路由列表，内容改变时刷新相关页面。
        def result(payload):
            if revision != self.route_revision:
                return
            routes, active = payload["routes"], payload["active_route"]
            if not self.routes_loaded or (routes, active) != (self.routes, self.active_route):
                self.routes, self.active_route = routes, active
                self.overview.update()
                self.route_page.update()
            self.routes_loaded = True
            if message:
                self.notice(message)

        self.request("GET", "/account/routes", callback=result)

    # 请求当前账号的语义规则库。
    def load_semantic(self):
        revision = self.semantic_revision

        # 加载请求期间规则库未被修改时才应用结果。
        def loaded(data):
            if revision == self.semantic_revision:
                self.set_semantic_library(data, reload_routes=False)

        self.request("GET", SEMANTIC_PATH, callback=loaded)

    # 更新本地语义规则库视图状态。
    def set_semantic_library(self, data, *, reload_routes=True):
        if data == self.semantic_library:
            return
        self.semantic_revision += 1
        self.semantic_library = data
        self.semantic_page.update()
        self.preview.refresh_semantic()
        self.overview.update()
        if reload_routes:
            self.reload_routes()

    # 退出账号并清理当前登录状态。
    def sign_out(self, switch=False):
        if not self.identity or self.signing_out:
            return
        self.signing_out = True
        self.auth.setEnabled(False)
        self.update_navigation()

        # 退出后清理账号数据，按需打开登录窗口。
        def done(status, payload, _):
            self.clear_account()
            if not (200 <= status < 300 or status == 401):
                self.notice(f"本地界面已退出。{error_text(status, payload)}", error=True)
            if switch:
                QTimer.singleShot(0, self.open_account)

        if self.gateway.state in READY:
            self.gateway.request("POST", "/auth/logout", done, token=self.identity["token"], timeout=3000)
        else:
            done(0, None, False)

    # 清理与当前账号相关的界面数据。
    def clear_account(self):
        if self.review_dialog is not None:
            self.review_dialog.done(0)
        self.identity = None
        self.avatar = QPixmap()
        self.epoch += 1
        self.routes_loaded = False
        self.routes = []
        self.active_route = None
        self.warming = False
        self.signing_out = False
        self.banner.hide()
        self.account.clear()
        self.admin.clear()
        self.workbench.clear()
        self.scanner.clear()
        self.debug_page.clear()
        self.preview.clear_text()
        self.preview.run_send.setEnabled(True)
        self.set_semantic_library({"rules": {}, "groups": {}}, reload_routes=False)
        self.preview.reset_policy()
        self.route_page.update()
        self.update_navigation()
        self.auth.setEnabled(self.gateway.state in READY)
        self.navigate("overview")
        self.overview.update()

    # 启动窗口关闭及后台服务清理流程。
    def closeEvent(self, event):
        if self.close_ready:
            super().closeEvent(event)
            return
        event.ignore()
        if self.closing:
            return
        self.closing = True
        self.workbench.clear()
        self.scanner.clear()
        self.gateway.timer.stop()
        self.centralWidget().setEnabled(False)
        self.top_status.setText("正在关闭控制台…")

        # 注销完成后停止本窗口启动的网关或直接关闭窗口。
        def stop(*_):
            if self.gateway.owns_process:
                self.gateway.stop()
            else:
                self.finish_close()

        if self.identity and self.gateway.state in READY:
            self.gateway.request("POST", "/auth/logout", stop, token=self.identity["token"], timeout=2500)
        else:
            stop()

    # 完成后台清理后的窗口关闭。
    def finish_close(self):
        self.close_ready = True
        QTimer.singleShot(0, self.close)
