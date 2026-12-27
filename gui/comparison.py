"""Sentence-level changes for the debug view, independent of protocol metadata."""
from difflib import SequenceMatcher
from html import escape
import json
import re
from itertools import zip_longest

from PySide6.QtWidgets import QTextBrowser

KINDS = {"user": "用户消息", "assistant": "助手正文", "text": "上下文", "tool_output": "工具结果",
         "tool_arguments": "工具参数", "reasoning_content": "思考内容", "refusal": "拒答内容"}
TOKEN_OR_CHAR = re.compile(r"\[PG_[0-9a-f]{12}_\d+\]|.", re.DOTALL)
BOUNDARY = re.compile(r"(?<=[。！？!?])|(?<=\.)\s+|[\r\n]+")


def text_pairs(before, after):
    """Compare decoded tool fields, ignoring whitespace and JSON escaping."""
    if before == after:
        return
    if isinstance(before, dict) and isinstance(after, dict) and before.keys() == after.keys():
        for key, value in before.items():
            yield from text_pairs(value, after[key])
    elif isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for a, b in zip(before, after):
            yield from text_pairs(a, b)
    else:
        yield str(before), str(after)


# 按句子对齐前后文本，只返回发生变化的句子对。
def sentence_pairs(before, after):
    # 按标点和换行拆分非空句子。
    def sentences(text):
        return [s.strip() for s in BOUNDARY.split(text) if s.strip()]

    left, right = sentences(before), sentences(after)
    # Align unchanged sentences even when a rewrite deletes a whole sentence.
    for op, i, j, k, end in SequenceMatcher(None, left, right).get_opcodes():
        if op != "equal":
            for a, b in zip_longest(left[i:j], right[k:end], fillvalue=""):
                if a != b:
                    yield a, b


# 先解码工具 JSON，再逐个字段比较变化。
def changed_sentences(change):
    before, after = change["before"], change["after"]
    if change["kind"] in ("tool_arguments", "tool_output"):
        try:
            before, after = json.loads(before), json.loads(after)
        except (ValueError, RecursionError):
            pass
    for a, b in text_pairs(before, after):
        yield from sentence_pairs(a, b)


# 对比原文和改写结果，返回带颜色标记的两段 HTML。
def highlight(a, b):
    left, right = [], []
    if max(len(a), len(b)) <= 600:
        # 把完整占位符视为一个单元，避免只高亮其中几位字符。
        old_units, new_units = TOKEN_OR_CHAR.findall(a), TOKEN_OR_CHAR.findall(b)
        edits = SequenceMatcher(None, old_units, new_units, autojunk=False).get_opcodes()
    else:
        # 长句整体标记，避免逐字比较拖慢界面。
        old_units, new_units = [a], [b]
        edits = [("replace", 0, 1, 0, 1)]
    for op, i, j, k, end in edits:
        old = escape("".join(old_units[i:j]))
        new = escape("".join(new_units[k:end]))
        if op != "equal":
            old = f'<span style="background:#ffe1c4;color:#7c370c">{old}</span>'
            new = f'<span style="background:#c8f3e7;color:#075348">{new}</span>'
        left.append(old)
        right.append(new)
    return "".join(left) if a else "（新增）", "".join(right) if b else "（已删除）"


class Comparison(QTextBrowser):
    # 创建只读的文本对照区。
    def __init__(self):
        super().__init__()
        self.setOpenLinks(False)
        self.setMinimumHeight(176)
        self.setPlaceholderText("选择请求后，仅显示发生变化的句子。")

    # 按出站脱敏和回复回填分别展示变化，限制每组展示条数。
    def show_trace(self, payload):
        sections = []
        truncated = payload.get("incomplete", False)
        for outgoing, title, old, new in ((True, "出站脱敏", "原始输入", "脱敏后"),
                                           (False, "回复回填", "回填前", "回填后")):
            rows = []
            for change in payload.get("changes", []):
                if change["outgoing"] != outgoing:
                    continue
                for a, b in changed_sentences(change):
                    if len(rows) >= 100:
                        truncated = True
                        break
                    left, right = highlight(a, b)
                    field = KINDS.get(change["kind"], "正文")
                    rows.append(f'<tr><td>{field}</td><td>{left}</td><td>{right}</td></tr>')
            if rows:
                sections.append(f'<table width="100%" cellpadding="6" cellspacing="2">'
                                f'<tr><td width="18%"><b>{title}</b></td><td width="41%"><b>{old}</b></td>'
                                f'<td width="41%"><b>{new}</b></td></tr>{"".join(rows)}</table>')
        if not sections:
            sections.append("本次请求未产生可对照的正文变化。")
        if truncated:
            sections.append("内容较长，仅显示部分变化。")
        self.setHtml("<br>".join(sections))
