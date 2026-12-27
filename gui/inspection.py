"""Local two-way privacy preview and live request/database inspection."""

import json
from math import ceil
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QDialog, QHBoxLayout, QSizePolicy, QSplitter, QTabWidget, QVBoxLayout, QWidget

from .comparison import Comparison
from .files import save_dialog
from .semantic import SelectionDialog, item_name
from .widgets import (
    ACTIONS, LEVELS, MAPPING_MODES, MODES, SelectBox, button, card, date_time, editor, fill_table, hit_summary, label, page, table,
)


# 创建用于展示隐私检测命中的表格。
def findings_table():
    widget = table(("命中内容", "检测来源", "字段", "字符范围", "实体类型", "可回填"))
    widget.setMinimumHeight(128)
    return widget


# 将返回的检测结果填入表格。
def show_findings(widget, findings):
    fill_table(widget, [
        (item["value"], item["gate"], item["field"], "–".join(map(str, item["offset"])) if item["offset"] else "—",
         item["entity_type"] or "—",
         {True: "是", False: "否", None: "—"}[item["restorable"]])
        for item in findings
    ])


class Preview:
    # 创建隐私预览页面，连接出站检测、模拟回填和结果导出操作。
    def __init__(self, app):
        self.app = app
        self.preview_id = None
        self.policy_signature = None
        self.semantic_refs = []
        self.policy_generation = 0
        self.steps = []
        self.view, layout = page("双向脱敏测试台", "独立选择检测强度和处理方式。检测模型沿用账号设置，入站测试使用你填写的模拟回复。")
        options, box = card()
        row = QHBoxLayout()
        row.addWidget(label("测试策略", "sectionTitle"))
        row.addStretch()
        row.addWidget(button("填入示例", self.sample))
        row.addWidget(button("清空", self.clear_text))
        box.addLayout(row)
        row = QHBoxLayout()
        self.level = SelectBox()
        for level, (name, _) in LEVELS.items():
            self.level.addItem(name, level)
        self.mode = SelectBox()
        for mode, name in MODES.items():
            self.mode.addItem(name, mode)
        for choice in (self.level, self.mode):
            choice.setSizeAdjustPolicy(SelectBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            choice.setMinimumContentsLength(11)
        self.level.setAccessibleName("测试检测强度")
        self.mode.setAccessibleName("测试处理方式")
        row.addWidget(label("检测强度"))
        row.addWidget(self.level, 1)
        row.addWidget(label("处理方式"))
        row.addWidget(self.mode, 1)
        box.addLayout(row)
        self.semantic_controls = QWidget()
        semantic = QHBoxLayout(self.semantic_controls)
        semantic.setContentsMargins(0, 0, 0, 0)
        self.semantic_summary = label("", "muted", wrap=True)
        semantic.addWidget(self.semantic_summary, 1)
        semantic.addWidget(button("选择规则和组", self.choose_rules))
        box.addWidget(self.semantic_controls)
        layout.addWidget(options)

        left, box = card("发给模型前")
        self.source = editor("输入一段要检测的文本", height=142)
        self.source.textChanged.connect(self.clear_result)
        box.addWidget(self.source, 1)
        self.run_send = button("运行出站检测", self.send, "primary")
        box.addWidget(self.run_send)
        self.forwarded = editor("脱敏后的文本会在此显示", readonly=True, height=142)
        box.addWidget(self.forwarded, 1)
        right, box = card("模型回复后")
        self.simulated = editor("可修改模拟回复，保留想测试的占位符", height=142)
        self.simulated.textChanged.connect(lambda: self.returned.clear())
        box.addWidget(self.simulated, 1)
        self.run_receive = button("运行正文回填", self.receive, "primary")
        self.run_receive.setEnabled(False)
        box.addWidget(self.run_receive)
        self.returned = editor("用户最终看到的文本", readonly=True, height=142)
        box.addWidget(self.returned, 1)
        compare = QHBoxLayout()
        compare.setSpacing(18)
        compare.addWidget(left, 1)
        compare.addWidget(right, 1)
        layout.addLayout(compare, 3)
        self.rewrite_card, box = card("语义改写")
        self.rewrite_status = label("", "muted", wrap=True)
        box.addWidget(self.rewrite_status)
        self.rewrite_candidate = editor("没有可展示的候选稿", readonly=True, height=110)
        self.rewrite_candidate.setAccessibleName("语义改写候选稿")
        box.addWidget(self.rewrite_candidate)
        layout.addWidget(self.rewrite_card)
        report, box = card("本次检测命中")
        self.details_button = button("查看逐步检测详情", self.show_steps)
        row = QHBoxLayout()
        row.addWidget(self.details_button)
        self.export_button = button("导出检测与推理结果", self.export_result)
        self.export_button.setEnabled(False)
        row.addWidget(self.export_button)
        row.addStretch()
        box.addLayout(row)
        self.summary = label("等待检测", "muted", wrap=True)
        box.addWidget(self.summary)
        self.findings = findings_table()
        self.findings.setMaximumHeight(208)
        box.addWidget(self.findings)
        layout.addWidget(report, 1)

        self.level.currentIndexChanged.connect(self.refresh_semantic)
        self.mode.currentIndexChanged.connect(self.refresh_semantic)
        self.refresh_semantic()

    # 恢复预览中的默认隐私检测设置。
    def reset_policy(self):
        self.semantic_refs = []
        self.level.setCurrentIndex(0)
        self.mode.setCurrentIndex(0)
        self.refresh_semantic()

    # 打开预览使用的语义规则选择界面。
    def choose_rules(self):
        dialog = SelectionDialog(self.app, self.app.semantic_library, self.semantic_refs)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.semantic_refs = dialog.selection
            self.refresh_semantic()
        dialog.deleteLater()

    # 刷新当前预览使用的语义规则信息。
    def refresh_semantic(self, *_):
        library = self.app.semantic_library
        rules, groups = library["rules"], library["groups"]
        self.semantic_refs = [key for key in self.semantic_refs if key in rules or key in groups]
        level = self.level.currentData()
        self.semantic_controls.setVisible(level == 3)
        self.semantic_summary.setText("已选  " + "、".join(item_name(library, key) for key in self.semantic_refs)
                                      if self.semantic_refs else "请为本次 L3 测试选择规则或规则组。")
        entries = []
        if level == 3:
            for key in self.semantic_refs:
                members = groups[key]["rule_ids"] if key in groups else (key,)
                entries.append((key, tuple(rules[member]["text"] for member in members)))
        signature = (level, self.mode.currentData(), tuple(entries))
        if signature != self.policy_signature:
            self.policy_generation += 1
            self.policy_signature = signature
            self.clear_result()

    # 填入示例测试文本。
    def sample(self):
        self.source.setPlainText("我的邮箱是 demo@example.com。请在回复里引用邮箱。")

    # 清空预览输入文本。
    def clear_text(self):
        self.source.clear()
        self.clear_result()

    # 清空当前的检测及回填结果。
    def clear_result(self):
        self.preview_id = None
        self.run_receive.setEnabled(False)
        self.forwarded.clear()
        self.simulated.clear()
        self.returned.clear()
        self.rewrite_card.hide()
        self.rewrite_status.clear()
        self.rewrite_candidate.clear()
        self.summary.setText("等待检测")
        self.steps = []
        self.details_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.detection_result = None
        fill_table(self.findings, [])

    # 将预览结果导出到本地文件。
    def export_result(self):
        if self.detection_result is not None:
            save_dialog(self.app, "privacygate-preview.json", {
                **self.detection_result, "restored_reply": self.returned.toPlainText(),
            })

    # 展示逐层检测的输入、发现及处理结果。
    def show_steps(self):
        dialog = QDialog(self.view)
        dialog.setWindowTitle("逐步检测详情")
        dialog.resize(920, 680)
        layout = QVBoxLayout(dialog)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        phases = {"detect": "正文初检", "metadata": "请求元数据",
                  "mask_findings": "清理语义发现", "recheck": "改写后复查"}
        names = {"gate1": "L1 规则", "gate2": "L2 实体", "gate3_analysis": "L3 语义分析",
                 "gate3_rewrite": "L3 语义改写"}
        for index, step in enumerate(self.steps, 1):
            title = names[step["stage"]]
            if "phase" in step:
                title += " · " + phases[step["phase"]]
            content = editor("", readonly=True)
            if "request" in step:
                request = step["request"]
                system, user = (message["content"] for message in request["messages"])
                sections = [f"模型：{request['model']}\n最大输出：{request['max_tokens']} tokens",
                            f"系统提示词\n{system}", f"用户输入 JSON\n{user}"]
                if "output" in step:
                    sections.append(f"模型原始正文\n{step['output']}\n\n结束原因：{step['finish_reason']}")
            else:
                sections = [f"检测输入\n{step['input']}"]
                if "hits" in step:
                    hits = json.dumps(step["hits"], ensure_ascii=False, indent=2)
                    sections.append(f"命中结果（{len(step['hits'])} 条）\n{hits}")
            if "error" in step:
                sections.append(f"错误：{step['error']}")
            content.setPlainText("\n\n".join(sections))
            tabs.addTab(content, f"{index}. {title}")
        layout.addWidget(button("关闭", dialog.accept), 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()
        dialog.deleteLater()

    # 根据当前检测等级和语义规则发起出站预览。
    # 成功后将脱敏文本填入模拟回复框，用预览编号关联后续回填。
    def send(self):
        text = self.source.toPlainText()
        level = self.level.currentData()
        if not text.strip() or len(text) > 8000:
            self.app.notice("请输入 1–8000 字符的测试文本。", error=True)
            return
        if level == 3 and not self.semantic_refs:
            self.choose_rules()
            if not self.semantic_refs:
                return
        self.clear_result()
        self.run_send.setEnabled(False)
        self.summary.setText("正在运行隐私检测…")
        generation = self.policy_generation

        # 显示出站脱敏结果、各层命中和语义改写校验状态。
        def result(payload):
            # 预览期间修改了文本或策略时，旧结果和对应的回填映射都应丢弃。
            if (text, generation) != (self.source.toPlainText(), self.policy_generation):
                return
            self.preview_id = payload["preview_id"]
            sent = payload["forwarded"]
            action = payload["action"]
            state = f"出站已阻断 · {ACTIONS.get(action, action)}" if sent is None else "出站检测完成"
            summary = f"{state}   ·   Gate 1 / 2 / 3 命中 {hit_summary(payload['hits'])}"
            if payload["omitted_findings"]:
                summary += f"   ·   另有 {payload['omitted_findings']} 条未展示"
            self.summary.setText(summary)
            self.steps = payload.get("steps", [])
            self.detection_result = {
                "level": level, "action": action, "hits": payload["hits"], "forwarded": sent,
                "rewrite": payload.get("rewrite"),
                "outputs": [{"stage": item["stage"], "output": item["output"]}
                            for item in self.steps if "output" in item],
            }
            self.export_button.setEnabled(True)
            self.details_button.setEnabled(bool(self.steps))
            rewrite = payload.get("rewrite")
            if rewrite:
                outcome = rewrite["result"]
                reason = {
                    "passed": "校验通过",
                    "empty": "校验失败 · 改写稿为空或只有空白字符",
                    "unchanged": "校验失败 · 改写稿与送给语义模型的文本完全相同",
                    "placeholders_changed": "校验失败 · 占位符内容或出现次数发生变化",
                    "sensitive_content": "校验失败 · 改写稿仍命中敏感内容",
                    "recheck_error": "校验中断 · L1 或 L2 复查出错",
                    "model_error": "改写失败 · 模型调用失败或返回格式无效",
                }[outcome]
                if outcome == "sensitive_content":
                    hits = rewrite["hits"]
                    reason += f"（L1 规则 {hits.get('gate1', 0)} 条，L2 实体 {hits.get('gate2', 0)} 条）"
                self.rewrite_status.setText(reason)
                self.rewrite_candidate.setPlainText(rewrite["candidate"] or "")
                self.rewrite_card.show()
            show_findings(self.findings, payload["findings"])
            self.forwarded.setPlainText(sent or "")
            self.simulated.setPlainText(sent or "")
            self.run_receive.setEnabled(bool(self.preview_id))

        # 恢复检测按钮并清理等待提示。
        def done():
            self.run_send.setEnabled(True)
            if self.summary.text() == "正在运行隐私检测…":
                self.summary.setText("等待检测")

        body = {"text": text, "level": level, "mode": self.mode.currentData(),
                "semantic_refs": self.semantic_refs if level == 3 else []}
        self.app.request("POST", "/account/preview/send", body=body,
                         callback=result, settled=done, timeout=300000)

    # 提交模拟回复进行本地占位符回填。
    def receive(self):
        text, preview_id = self.simulated.toPlainText(), self.preview_id
        if not preview_id or not text.strip() or len(text) > 8000:
            self.app.notice("请填写 1–8000 字符的模拟回复。", error=True)
            return
        self.run_receive.setEnabled(False)

        # 核对预览编号和模拟文本后显示回填结果。
        def result(payload):
            if preview_id == self.preview_id and text == self.simulated.toPlainText():
                self.returned.setPlainText(payload["returned"])

        self.app.request("POST", "/account/preview/receive", body={"text": text, "preview_id": preview_id},
                         callback=result, settled=lambda: self.run_receive.setEnabled(bool(self.preview_id)))


class ReviewDialog(QDialog):
    # 展示待确认请求的原文、检测详情和剩余处理时间。
    def __init__(self, app, review):
        popup = app.workbench.agent.popup
        super().__init__(popup if popup.isActiveWindow() else app)
        self.app = app
        self.request_id = review["request_id"]
        self.setWindowTitle("Gate 3 人工确认")
        self.resize(850, 620)
        layout = QVBoxLayout(self)
        issue = review["issue"]
        status = ACTIONS.get(issue, issue)
        layout.addWidget(label(f"请求已暂停 · {review['route']} · {status}", "sectionTitle", wrap=True))
        reasons = {"empty": "改写为空", "unchanged": "改写未发生变化", "placeholders_changed": "占位符发生变化",
                   "sensitive_content": "复查仍命中敏感内容"}
        reason = reasons.get(review.get("reason"))
        if reason:
            layout.addWidget(label(reason, "error"))
        self.source = f"{review.get('client', 'Harness')} · 请求 {self.request_id[:10]}"
        self.deadline = monotonic() + review.get("remaining_seconds", 60)
        self.countdown = label("", "muted")
        layout.addWidget(self.countdown)
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        tabs = QTabWidget()
        try:
            messages = json.loads(review["source"])["messages"]
            prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        except (ValueError, KeyError, TypeError, StopIteration):
            prompt = None
        if isinstance(prompt, str):
            field = editor(readonly=True)
            field.setPlainText(prompt)
            tabs.addTab(field, "本轮输入")
        for title, value in (
            ("完整请求", review["source"]),
            ("语义模型判断", "\n\n".join(hit["value"] for hit in review["findings"]) or "没有可显示的语义命中。"),
        ):
            field = editor(readonly=True)
            field.setPlainText(value)
            tabs.addTab(field, title)
        layout.addWidget(tabs, 1)
        layout.addWidget(label("当前请求尚未发送。跳过 L3 后仍会执行规则和实体检测，但对话历史和工具结果中的语义隐私可能原样发送。关闭或按 Esc 将停止请求。", "muted", wrap=True))
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.skip = button("仅本次跳过 L3…", lambda: self.confirming(True))
        self.edit = button("停止请求，返回修改", self.reject, "primary")
        self.cancel = button("返回检查", lambda: self.confirming(False))
        self.send = button("确认风险并发送本次请求", lambda: self.decide("ignore_gate3"))
        for control in (self.skip, self.edit, self.cancel, self.send):
            actions.addWidget(control)
            control.setAutoDefault(False)
        self.confirming(False)
        self.tick()

    # 更新人工确认操作的界面状态。
    def confirming(self, active):
        # Keep both the countdown and the original input visible during consent.
        self.skip.setVisible(not active)
        self.edit.setVisible(not active)
        self.cancel.setVisible(active)
        self.send.setVisible(active)
        safe = self.cancel if active else self.edit
        safe.setDefault(True)
        safe.setFocus()

    # 刷新人工确认剩余时间。
    def tick(self):
        remaining = max(0, ceil(self.deadline - monotonic()))
        self.countdown.setText(f"{self.source}     剩余 {remaining} 秒 · 超时自动阻断")
        if not remaining and self.isEnabled():
            self.done(0)

    # 处理人工确认请求完成后的状态。
    def done(self, result):
        self.timer.stop()
        super().done(result)

    # 关闭确认框时通知客户端修改后重新发送。
    def reject(self):
        self.decide("edit")

    # 提交当前待确认请求的处理决定。
    def decide(self, decision):
        if not self.isEnabled():
            return
        if decision == "ignore_gate3" and not self.send.isVisible():
            return
        if self.app.review_dialog is not self or monotonic() >= self.deadline:
            return
        self.setEnabled(False)
        self.app.request("POST", f"/account/reviews/{self.request_id}", body={"decision": decision},
                         callback=lambda _: self.accept(), settled=lambda: self.setEnabled(True))


class DebugPage:
    STAGES = {"received": "Harness 原始输入", "forwarded": "脱敏后请求", "upstream_reply": "上游原始响应",
              "returned": "返回 Harness", "mappings": "占位符映射",
              "fallback": "出站降级", "response_fallback": "回复降级"}

    # 创建审计列表、请求跟踪和会话映射查看页。
    def __init__(self, app):
        self.app = app
        self.events = []
        self.sessions = []
        self.selected_request = None
        self.selected_session = None
        self.audit_pending = False
        self.audit_offset = 0
        self.session_offset = 0
        self.mapping_offset = 0
        self.page_size = 30
        self.view, layout = page("Debug 调试台", "自动抓取请求和回复原文，可能含敏感信息。抓取缓存仅存于内存，每条保留 15 分钟，全局最多 32 条。")
        self.tabs = QTabWidget()
        self.tabs.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.tabs.setMinimumHeight(598)
        self.tabs.addTab(self.build_trace(), "真实请求链路")
        self.tabs.addTab(self.build_database(), "SQLite 与会话映射")
        self.tabs.currentChanged.connect(self.enter)
        layout.addWidget(self.tabs, 1)
        self.expiry = QTimer(self.view, singleShot=True)
        self.expiry.timeout.connect(self.expire_trace)
        self.timer = QTimer(self.view, interval=4000)
        self.timer.timeout.connect(self.poll_audit)
        self.timer.start()

    # 构建请求调试跟踪界面。
    def build_trace(self):
        frame = QWidget()
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(12)
        audit, box = card()
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(label("请求审计 · SQLite", "sectionTitle"), 1)
        row.addWidget(button("刷新", lambda: self.refresh_audit(0)))
        self.audit_newer = button("上一页", lambda: self.refresh_audit(self.audit_offset - self.page_size))
        self.audit_older = button("下一页", lambda: self.refresh_audit(self.audit_offset + self.page_size))
        row.addWidget(self.audit_newer)
        row.addWidget(self.audit_older)
        box.addLayout(row)
        self.audit = table(("请求 ID", "时间", "路由", "结果", "命中 1/2/3", "耗时"))
        self.audit.setMinimumHeight(130)
        self.audit.itemSelectionChanged.connect(self.load_trace)
        box.addWidget(self.audit)

        chain, box = card()
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        self.trace_status = label("选择一条已抓取的请求。", "muted", wrap=True)
        row = QHBoxLayout()
        row.addWidget(self.trace_status, 1)
        self.export_button = button("导出 AI 回复", self.export_reply)
        self.export_button.setEnabled(False)
        row.addWidget(self.export_button)
        box.addLayout(row)
        self.stages = {}
        self.trace_tabs = QTabWidget()
        self.comparison = Comparison()
        self.trace_tabs.addTab(self.comparison, "简明对照")
        tabs = QTabWidget()
        for step, title in self.STAGES.items():
            self.stages[step] = editor("此阶段无数据", readonly=True, height=145)
            self.stages[step].setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            tabs.addTab(self.stages[step], title)
        self.findings = findings_table()
        self.trace_tabs.addTab(tabs, "完整链路")
        self.trace_tabs.addTab(self.findings, "检测与提取")
        box.addWidget(self.trace_tabs, 1)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(9)
        splitter.addWidget(audit)
        splitter.addWidget(chain)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        outer.addWidget(splitter, 1)
        self.audit_newer.setEnabled(False)
        self.audit_older.setEnabled(False)
        return frame

    # 构建数据库及会话映射检查界面。
    def build_database(self):
        frame = QWidget()
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(12, 12, 12, 12)
        sessions, box = card()
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(label("SQLite 会话记录", "sectionTitle"), 1)
        row.addWidget(button("刷新", lambda: self.refresh_sessions(0)))
        self.session_newer = button("上一页", lambda: self.refresh_sessions(self.session_offset - self.page_size))
        self.session_older = button("下一页", lambda: self.refresh_sessions(self.session_offset + self.page_size))
        row.addWidget(self.session_newer)
        row.addWidget(self.session_older)
        box.addLayout(row)
        self.session_table = table(("会话 ID", "路由", "创建时间", "最近使用"))
        self.session_table.itemSelectionChanged.connect(self.load_mappings)
        box.addWidget(self.session_table)
        mapping, box = card()
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(label("所选会话的映射", "sectionTitle"), 1)
        self.mapping_newer = button("上一页", lambda: self.fetch_mappings(self.mapping_offset - self.page_size))
        self.mapping_older = button("下一页", lambda: self.fetch_mappings(self.mapping_offset + self.page_size))
        row.addWidget(self.mapping_newer)
        row.addWidget(self.mapping_older)
        box.addLayout(row)
        self.mapping_mode = label("", "muted", wrap=True)
        box.addWidget(self.mapping_mode)
        self.mapping_status = label("请选择会话。", "muted", wrap=True)
        box.addWidget(self.mapping_status)
        self.mapping_table = table(("占位符", "实体类型", "过期时间"))
        box.addWidget(self.mapping_table)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(9)
        splitter.addWidget(sessions)
        splitter.addWidget(mapping)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        outer.addWidget(splitter, 1)
        for item in (self.session_newer, self.session_older, self.mapping_newer, self.mapping_older):
            item.setEnabled(False)
        return frame

    # 重新获取调试页面所需的数据。
    def refresh(self):
        self.refresh_audit(0)
        self.refresh_sessions(0)

    # 进入调试页面并加载相关信息。
    def enter(self, *_):
        if self.tabs.currentIndex() == 1:
            self.refresh_sessions(self.session_offset)
        else:
            self.refresh_audit(self.audit_offset)

    # 清理当前账号的调试视图。
    def clear(self):
        self.events = []
        self.sessions = []
        self.audit_pending = False
        self.audit_offset = 0
        self.session_offset = 0
        self.selected_request = None
        self.selected_session = None
        self.trace_tabs.setCurrentIndex(0)
        self.audit_load = None
        for control in (self.audit_newer, self.audit_older, self.session_newer, self.session_older,
                        self.mapping_newer, self.mapping_older):
            control.setEnabled(False)
        self.trace_status.setText("选择一条已抓取的请求。")
        self.mapping_status.setText("请选择会话。")
        for widget in (self.audit, self.session_table, self.mapping_table):
            fill_table(widget, [])
        self.mapping_mode.clear()
        self.clear_trace()

    # 将选定请求的回复导出到文件。
    def export_reply(self):
        key = self.selected_request
        if key:
            self.app.request("GET", f"/account/debug/{key}/result",
                             callback=lambda data: save_dialog(self.app, f"reply-{key}.json", data))

    # 清空当前展示的请求详情。
    def clear_trace(self):
        self.expiry.stop()
        self.export_button.setEnabled(False)
        self.comparison.clear()
        for widget in self.stages.values():
            widget.clear()
        show_findings(self.findings, [])

    # 原文抓取过期后清空详情，保留审计列表。
    def expire_trace(self):
        self.clear_trace()
        self.trace_status.setText("该请求的原文抓取已过期，审计记录仍可查看。")

    # 只在审计首页可见且无请求进行时自动刷新。
    def poll_audit(self):
        if (self.app.current_page == "debug" and self.tabs.currentIndex() == 0
                and self.audit_offset == 0 and not self.audit_pending):
            self.refresh_audit(0)

    # 重新获取审计记录。
    def refresh_audit(self, offset):
        if not self.app.can_manage:
            return
        self.audit_pending = True
        # 用请求标记区分连续翻页，防止较早的响应覆盖当前页。
        ticket = self.audit_load = object()
        path = f"/admin/audit?limit={self.page_size + 1}&offset={max(0, offset)}"

        # 刷新审计列表和翻页按钮，按请求 ID 恢复选中行。
        def result(payload):
            if ticket is not self.audit_load:
                return
            self.audit_offset = max(0, offset)
            events = payload["events"]
            self.audit_newer.setEnabled(self.audit_offset > 0)
            # 多取一条记录判断是否还有下一页，表格只展示当前页。
            self.audit_older.setEnabled(len(events) > self.page_size)
            if self.events == events[:self.page_size] and self.events:
                return
            self.events = events[:self.page_size]
            selected = self.selected_request
            self.audit.clearSelection()
            fill_table(self.audit, [
                (event["request_id"], date_time(event["created_at"]), event["model"] or "—",
                 ACTIONS.get(event["action"], event["action"]), hit_summary(event["hits"]), f"{event['elapsed_ms']} ms")
                for event in self.events
            ])
            row = next((row for row, event in enumerate(self.events) if event["request_id"] == selected), None)
            if row is not None:
                self.audit.selectRow(row)

        # 仅结束当前审计请求的加载状态。
        def settled():
            if ticket is self.audit_load:
                self.audit_pending = False
        self.app.request("GET", path, callback=result, settled=settled)

    # 加载选中请求的处理跟踪详情。
    def load_trace(self):
        self.clear_trace()
        row = self.audit.currentRow()
        if not self.audit.selectedItems() or not 0 <= row < len(self.events):
            self.selected_request = None
            self.trace_status.setText("选择一条已抓取的请求。")
            return
        request_id = self.selected_request = self.events[row]["request_id"]
        self.trace_status.setText(f"{request_id} · 正在读取")

        # 展示当前请求的处理步骤、命中详情和文本对照。
        def result(payload):
            # 详情返回时用户可能已切换请求，先核对选中项。
            if request_id != self.selected_request:
                return
            if "stages" not in payload:
                self.trace_status.setText(f"{request_id} · 该请求没有可用的原文抓取。上方仍可查看 SQLite 审计。")
                return
            self.export_button.setEnabled("returned" in payload["stages"])
            for step, text in payload["stages"].items():
                if step in self.stages:
                    self.stages[step].setPlainText(text)
            self.expiry.start(int(payload.get("remaining_seconds", 900) * 1000))
            self.comparison.show_trace(payload)
            show_findings(self.findings, payload["findings"])
            mapping = MAPPING_MODES.get(payload["mapping_mode"], "尚未建立")
            details = f"{request_id} · 映射 {mapping}"
            if payload.get("session_id"):
                details += f" · 会话 {payload['session_id']}"
            if payload["omitted_findings"]:
                details += f" · 另有 {payload['omitted_findings']} 条命中未展示"
            self.trace_status.setText(details)

        self.app.request("GET", f"/account/debug/{request_id}", callback=result, allow=(404,))

    # 刷新会话列表。
    def refresh_sessions(self, offset=0):
        if not self.app.can_manage:
            return
        profile = f"/admin/profiles/{self.app.identity['profile_id']}"
        self.app.request("GET", profile, callback=self.show_mapping_mode)
        path = f"{profile}/sessions?limit={self.page_size + 1}&offset={max(0, offset)}"

        # 更新会话列表及分页状态。
        def result(payload):
            self.session_offset = max(0, offset)
            sessions = payload["sessions"]
            self.session_newer.setEnabled(self.session_offset > 0)
            self.session_older.setEnabled(len(sessions) > self.page_size)
            if self.sessions == sessions[:self.page_size]:
                if not self.sessions:
                    self.mapping_status.setText("当前账号还没有显式创建的会话。")
                return
            self.sessions = sessions[:self.page_size]
            selected = self.selected_session
            self.session_table.clearSelection()
            fill_table(self.session_table, [
                (item["id"], item["model"], date_time(item["created_at"]), date_time(item["active_at"]))
                for item in self.sessions
            ])
            row = next((row for row, item in enumerate(self.sessions) if item["id"] == selected), None)
            if row is not None:
                self.session_table.selectRow(row)
            elif not self.sessions:
                self.mapping_status.setText("当前账号还没有显式创建的会话。")

        self.app.request("GET", path, callback=result)

    # 展示实际使用的占位符映射模式。
    def show_mapping_mode(self, profile):
        configured = MAPPING_MODES[profile["mapping_mode"]]
        effective = MAPPING_MODES[profile["effective_mapping_mode"]]
        message = f"配置方式 · {configured}"
        if configured != effective:
            message += f"   |   实际使用 · {effective}"
        if profile["mapping_mode"] == "persistent":
            message += "   |   SQLite 中的原值以密文保存。"
        self.mapping_mode.setText(message)

    # 加载选中会话的映射数据。
    def load_mappings(self):
        self.selected_session = None
        self.mapping_offset = 0
        self.mapping_newer.setEnabled(False)
        self.mapping_older.setEnabled(False)
        fill_table(self.mapping_table, [])
        row = self.session_table.currentRow()
        if not self.session_table.selectedItems() or not 0 <= row < len(self.sessions):
            self.mapping_status.setText("请选择会话。")
            return
        self.selected_session = self.sessions[row]["id"]
        self.fetch_mappings(0)

    # 分页请求会话映射摘要。
    def fetch_mappings(self, offset):
        session = self.selected_session
        if not session or not self.app.can_manage:
            return
        profile = self.app.identity["profile_id"]
        path = f"/admin/profiles/{profile}/sessions/{session}/mappings?limit={self.page_size + 1}&offset={max(0, offset)}"

        # 显示所选会话的有效占位符及过期时间。
        def result(payload):
            if session != self.selected_session:
                return
            mappings = payload["mappings"]
            self.mapping_offset = max(0, offset)
            fill_table(self.mapping_table, [
                (item["placeholder"], item["entity_type"], date_time(item["expires_at"]))
                for item in mappings[:self.page_size]
            ])
            self.mapping_status.setText("所选会话的有效映射" if mappings else "所选会话没有可显示的有效映射。")
            self.mapping_newer.setEnabled(self.mapping_offset > 0)
            self.mapping_older.setEnabled(len(mappings) > self.page_size)

        self.app.request("GET", path, callback=result)
