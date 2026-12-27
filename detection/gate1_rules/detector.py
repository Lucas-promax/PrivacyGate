"""本地凭证与结构化 PII 匹配、结构校验与文件位置归一化。"""
import re
from bisect import bisect_right
from pathlib import Path

from .extractors import Extractor, TextExtractor
from .models import Finding, TextDocument
from .rules import BUILTIN_RULES, ENTROPY_RULES, NETWORK_RULES, Rule
from .filters import is_placeholder, is_reference
from .validators import VALIDATORS, validate


class RuleDetector:
    # 初始化规则集合及扫描配置。
    def __init__(self, rules: tuple[Rule, ...] | None = None, *, include_entropy=True,
                 include_network=False, filter_placeholders=True):
        self.rules = tuple(rules) if rules is not None else (
            BUILTIN_RULES + (ENTROPY_RULES if include_entropy else ()) + (NETWORK_RULES if include_network else ()))
        self.filter_placeholders = filter_placeholders
        if len({r.id for r in self.rules}) != len(self.rules):
            raise ValueError('规则 ID 必须唯一')
        self.patterns = []
        for rule in self.rules:
            if not rule.id or rule.status not in {'match', 'suspected'} or not 0 <= rule.confidence <= 1:
                raise ValueError('无效规则元数据')
            if rule.validator not in VALIDATORS:
                raise ValueError('未知规则校验器')
            pattern = re.compile(rule.pattern, rule.flags)
            if rule.group != 'literal':
                if isinstance(rule.group, str) and rule.group not in pattern.groupindex:
                    raise ValueError('不存在的规则捕获组')
                if isinstance(rule.group, int) and not 0 <= rule.group <= pattern.groups:
                    raise ValueError('不存在的规则捕获组')
            elif not any(g in pattern.groupindex for g in ('double', 'single', 'backtick', 'bare')):
                raise ValueError('literal 规则缺少值捕获组')
            self.patterns.append((rule, pattern))

    # 依次匹配规则，过滤占位符和变量引用，再按类型校验候选值。
    # 多行凭据按完整块定位，结果按原文位置排序并按规则去重。
    def detect(self, document: TextDocument) -> list[Finding]:
        text = document.text
        # 先记录每行起点，后续用二分查找定位命中行。CRLF 按一次换行计算。
        starts = [0] + [m.end() for m in re.finditer(r'\r\n|\r|\n', text)]

        # 将字符偏移转换为从 1 开始的行号和列号。
        def position(offset):
            row = bisect_right(starts, offset) - 1
            return row + 1, offset - starts[row] + 1

        found = []
        # 私钥扩展以每个头部到下一个头部为限，避免多头部输入反复搜索整个文件。
        for rule, pattern in self.patterns:
            matches = list(pattern.finditer(text)) if rule.id == 'private_key' else pattern.finditer(text)
            for index, match in enumerate(matches):
                group = rule.group
                # 只取实际匹配的值，保留引号和赋值符号，便于后续替换。
                if group == 'literal':
                    group = next(g for g in ('double', 'single', 'backtick', 'bare') if match.groupdict().get(g) is not None)
                start, end = match.span(group)
                value = text[start:end]
                if start < 0 or end <= start:
                    continue
                if self.filter_placeholders and is_placeholder(value):
                    continue
                if rule.validator == 'assignment' and is_reference(match):
                    continue
                valid, status, reason = validate(rule.validator, value)
                if not valid:
                    continue
                status, reason = status or rule.status, reason or rule.reason
                if rule.id == 'private_key':
                    label = match.group('label')
                    bound = matches[index + 1].start() if index + 1 < len(matches) else len(text)
                    closing = re.compile(r'(?:-----|----)[ \t]*END ' + re.escape(label) + r'[ \t]*(?:-----|----)')
                    tail = closing.search(text, match.end(), bound)
                    if tail:
                        end = tail.end()
                        status, reason = 'match', '私钥头尾标签配对；未执行密码学有效性验证'
                        if not text[match.end():tail.start()].strip():
                            status, reason = 'suspected', '私钥标签配对但内容为空'
                    else:
                        status, reason = 'suspected', '私钥头部缺少配对尾部，可能截断或仅为格式说明'
                if rule.id == 'putty_private_key':
                    # PPK 的最后一行是 Private-MAC；只在存在私钥区时扩展完整块。
                    bound = min(len(text), end + 1024 * 1024)
                    next_header = text.find('PuTTY-User-Key-File-', end, bound)
                    if next_header >= 0:
                        bound = next_header
                    tail = re.search(r'(?m)^Private-MAC:[ \t]*[a-fA-F0-9]+', text[end:bound])
                    if tail and 'Private-Lines:' in text[end:end + tail.start()]:
                        end += tail.end()
                        reason = 'PuTTY PPK 包含 Private-Lines 与 Private-MAC；未验证 MAC'
                if rule.id == 'yaml_secret_block':
                    base_indent = len(match.group('indent'))
                    content_start = None
                    content_end = end
                    # 只扫描紧随头部、缩进更深的行；保留连续原文字符位置。
                    for source_line in re.compile(r'[^\r\n]*(?:\r\n|\r|\n|$)').finditer(text, end):
                        raw_line = source_line.group()
                        cursor = source_line.start()
                        stripped = raw_line.lstrip(' \t')
                        indent = len(raw_line) - len(stripped)
                        if raw_line.strip() and indent <= base_indent:
                            break
                        if raw_line.strip():
                            if content_start is None:
                                content_start = cursor + indent
                            content_end = cursor + len(raw_line.rstrip('\r\n'))
                    if content_start is None:
                        continue
                    start, end = content_start, content_end
                    reason = 'YAML 敏感字段的缩进块原文；未进行折叠或转义以保留位置'
                line, column = position(start)
                end_line, end_column = position(end)
                confidence = rule.confidence if status == rule.status else (.9 if status == 'match' else .6)
                entity_type = rule.entity_type
                # 通用赋值规则按字段名细分类型，忽略下划线、连字符和点号。
                if entity_type == 'CREDENTIAL':
                    field = match.groupdict().get('field') or match.groupdict().get('tag') or ''
                    normalized = re.sub(r'[_\-.]', '', field).lower()
                    if any(word in normalized for word in ('password', 'passwd', 'pwd', 'dbpass', 'databasepass', 'contraseña', 'contrasena', '密码')):
                        entity_type = 'PASSWORD'
                    elif 'token' in normalized or '令牌' in normalized:
                        entity_type = 'TOKEN'
                    elif 'privatekey' in normalized or 'privkey' in normalized:
                        entity_type = 'PRIVATE_KEY_CANDIDATE'
                    elif 'key' in normalized or '密钥' in normalized:
                        entity_type = 'API_KEY'
                    elif 'secret' in normalized:
                        entity_type = 'SECRET'
                found.append(Finding(document.path, entity_type, rule.id, status,
                                     confidence, start, end, line, column, end_line, end_column,
                                     reason, document.section, rule.category))
        # 私钥内部的片段提示已有完整头部依据；其他规则同位置证据保留给调用方。
        keys = [f for f in found if f.rule_id == 'private_key']
        keys.sort(key=lambda f: f.start)
        key_starts = [f.start for f in keys]
        unique = {}
        for f in found:
            if f.rule_id == 'private_key_fragment':
                index = bisect_right(key_starts, f.start) - 1
                if index >= 0 and f.end <= keys[index].end:
                    continue
            unique[f.start, f.end, f.rule_id] = f
        return sorted(unique.values(), key=lambda f: (f.start, f.end, f.rule_id))

    # 提取文件文本并扫描，返回对应文件的检测结果。
    def scan_file(self, path: str | Path, extractor: Extractor | None = None) -> list[Finding]:
        documents = (extractor or TextExtractor()).extract(Path(path))
        return [finding for document in documents for finding in self.detect(document)]
