"""Local provider settings for both MiniAgent interfaces."""
import json
from copy import deepcopy
from urllib.parse import urlsplit

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
)

from .choice import ChoiceBox
from .config import save_settings


class ModelDialog(QDialog):
    # 在配置副本上编辑模型参数，保存时才写入本地文件。
    def __init__(self, parent, settings, current):
        super().__init__(parent)
        self.setWindowTitle("MiniAgent · 模型设置")
        self.setMinimumWidth(520)
        self.settings = deepcopy(settings)
        self.models = self.settings["models"]
        layout = QFormLayout(self)
        self.select = ChoiceBox()
        self.select.addItem("＋ 添加模型", "")
        for name in self.models:
            self.select.addItem(name, name)
        layout.addRow("配置", self.select)
        self.alias = QLineEdit()
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://example.com/v1")
        self.model = QLineEdit()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.extra = QPlainTextEdit()
        self.extra.setMaximumHeight(110)
        self.extra.setPlaceholderText('JSON 对象，例如 {"temperature": 0.5}')
        self.streaming = QCheckBox("流式输出")
        self.default = QCheckBox("新会话默认使用此模型")
        for title, widget in [("别名", self.alias), ("Base URL", self.url), ("Model", self.model),
                              ("API Key", self.key), ("额外参数", self.extra), ("", self.streaming), ("", self.default)]:
            layout.addRow(title, widget)
        info = QLabel("配置与 TUI 共用，凭据以明文保存在本机。修改地址时需重新填写密钥。")
        info.setWordWrap(True)
        layout.addRow(info)
        self.remove = QPushButton("删除配置")
        self.remove.clicked.connect(self.delete)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addRow(self.remove, buttons)
        self.select.setCurrentIndex(max(0, self.select.findData(current)))
        self.select.currentIndexChanged.connect(self.load)
        self.url.textEdited.connect(lambda _: self.key.clear())
        self.load()

    # 将选定模型配置加载到编辑表单。
    def load(self):
        name = self.select.currentData()
        config = self.models.get(name, {})
        self.alias.setText(name)
        self.alias.setReadOnly(bool(name))
        self.url.setText(config.get("base_url", ""))
        self.model.setText(config.get("model", ""))
        self.key.setText(config.get("api_key", ""))
        self.extra.setPlainText(json.dumps(config["extra_body"], ensure_ascii=False) if "extra_body" in config else "")
        self.streaming.setChecked(config.get("stream", True))
        self.default.setChecked(not self.models or self.settings["default_model"] == name)
        self.remove.setEnabled(bool(name) and len(self.models) > 1)

    # 删除选中的模型配置。
    def delete(self):
        if QMessageBox.question(self, "删除模型", "删除这条本地模型配置？已有会话保留。") != QMessageBox.Yes:
            return
        del self.models[self.select.currentData()]
        if self.settings["default_model"] not in self.models:
            self.settings["default_model"] = next(iter(self.models))
        self.commit("")

    # 收集并校验表单中的模型参数。
    def save(self):
        name = self.alias.text().strip()
        try:
            if not name or (not self.select.currentData() and name in self.models):
                raise ValueError("请填写唯一的模型别名。")
            url = urlsplit(self.url.text().strip())
            if url.scheme not in ("http", "https") or not url.hostname or url.username or not self.model.text().strip():
                raise ValueError("请检查 Base URL 和模型名。")
            extra = json.loads(self.extra.toPlainText().strip() or "{}")
            if not isinstance(extra, dict):
                raise ValueError("额外参数需要 JSON 对象。")
        except ValueError as exc:
            QMessageBox.warning(self, "配置无效", str(exc))
            return
        config = self.models.setdefault(name, {})
        config.update(base_url=url.geturl().rstrip("/"), model=self.model.text().strip(), stream=self.streaming.isChecked())
        for k, v in (("extra_body", extra), ("api_key", self.key.text().strip())):
            if v:
                config[k] = v
            else:
                config.pop(k, None)
        if self.default.isChecked() or not self.settings["default_model"]:
            self.settings["default_model"] = name
        self.commit(name)

    # 提交当前模型配置修改。
    def commit(self, alias):
        try:
            save_settings(self.settings)
        except OSError:
            QMessageBox.warning(self, "设置未保存", "无法写入本机模型配置。")
            return
        self.selected = alias
        self.accept()
