"""Host integration only. MiniAgent owns its settings, history and model requests."""
from PySide6.QtWidgets import QDialog, QInputDialog, QMessageBox, QVBoxLayout, QWidget

from MiniAgent.miniagent.config import save_settings
from MiniAgent.miniagent.gui import MiniAgent


class AgentPage:
    # 将 MiniAgent 嵌入主窗口，并绑定独立窗口的切换操作。
    def __init__(self, app):
        self.app = app
        self.view = QWidget()
        self.layout = QVBoxLayout(self.view)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.panel = MiniAgent(embedded=True)
        self.layout.addWidget(self.panel)
        self.panel.back.connect(self.back)
        self.panel.connect_provider.connect(self.connect)
        self.panel.popout.connect(self.detach)
        self.popup = QDialog(app)
        self.popup.setWindowTitle("MiniAgent")
        self.popup.resize(1120, 800)
        QVBoxLayout(self.popup).setContentsMargins(0, 0, 0, 0)
        self.popup.finished.connect(self.dock)

    # 返回网关管理界面。
    def back(self):
        self.popup.close()
        self.app.navigate("overview")

    # 将嵌入的 MiniAgent 窗口独立显示。
    def detach(self):
        if self.popup.isVisible():
            self.popup.close()
            return
        # 移动原有面板，保留会话状态和正在运行的任务。
        self.popup.layout().addWidget(self.panel)
        self.panel.pop.setText("嵌回主窗口")
        self.panel.show()
        self.popup.show()
        self.app.navigate("overview")

    # 将独立 MiniAgent 窗口重新嵌入主界面。
    def dock(self, *_):
        self.layout.addWidget(self.panel)
        self.panel.pop.setText("独立窗口 ↗")
        self.panel.show()

    # 初始化或显示 MiniAgent 页面。
    def enter(self):
        if self.popup.isVisible():
            self.popup.close()
        self.panel.enter()

    # 建立 MiniAgent 与当前账号网关的接入配置。
    def connect(self):
        if self.panel.process:
            return
        if not self.app.can_manage:
            self.app.notice("请先登录 PrivacyGate，再添加网关模型。", error=True)
            self.back()
            self.app.open_account()
            return
        self.app.request("GET", "/account/routes", callback=self.offer)

    # 列出支持工具调用的路由，确认后申请接入令牌。
    # 保存配置失败时撤销新令牌，避免留下无法使用的凭据。
    def offer(self, data):
        routes = [r for r in data["routes"] if r["tool_calls"]]
        if not routes:
            QMessageBox.information(self.panel, "连接 PrivacyGate", "请先在上游路由配置支持工具调用的模型。")
            return
        names = [r["alias"] for r in routes]
        epoch = self.app.epoch
        picker = QInputDialog(self.panel)
        picker.setWindowTitle("连接 PrivacyGate")
        picker.setLabelText("选择路由。确认后将生成 Harness 令牌，并以明文写入本机 MiniAgent 配置。\n"
                            "退出网关账号后仍可使用，直到在「我的账号」中撤销令牌。")
        picker.setOption(QInputDialog.UseListViewForComboBoxItems)
        picker.setComboBoxItems(names)
        picker.setTextValue(names[0])
        picker.setOkButtonText("连接")
        picker.setCancelButtonText("取消")
        accepted = picker.exec()
        alias = picker.textValue()
        picker.deleteLater()
        if not accepted or epoch != self.app.epoch:
            return
        if not self.panel.reload_models():
            return
        settings = self.panel.settings
        name = "PrivacyGate · "+alias
        if name in settings["models"]:
            QMessageBox.information(self.panel, "已存在", "请在模型设置中管理同名配置。")
            return

        # 将新签发的令牌写入本地模型配置并切换到该模型。
        def created(result):
            settings["models"][name] = dict(base_url=self.app.gateway.endpoint, model=alias,
                api_key=result["token"], stream=True)
            settings["default_model"] = settings["default_model"] or name
            try:
                save_settings(settings)
            except OSError:
                # 本地配置写入失败时，撤销刚签发的接入令牌。
                self.app.request("DELETE", "/account/tokens/"+result["id"])
                self.panel.status.setText("无法写入 MiniAgent 配置。")
                return
            self.panel.choose(name)
            self.panel.status.setText("已连接 "+name)
        self.app.request("POST", "/account/tokens", body={"label": "MiniAgent GUI"}, callback=created)

    # 在主窗口关闭时停止 MiniAgent 任务并关闭独立窗口。
    def clear(self):
        if self.app.closing:
            self.panel.stop()
            self.popup.close()
