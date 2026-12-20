"""只过滤明确占位/引用；不对短密码、测试前缀或注释作全局忽略。"""
import re


# 判断字符串是否属于明确的示例占位符。
def is_placeholder(value):
    return bool(re.fullmatch(
        r'(?:\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*|\{\{[^}]+\}\}|<[^>]+>|\*+|(?:your[_-](?:api[_-]?key|password|token|secret)|(?:api[_-]?key|password|token|secret)[_-]here)|changeme|redacted|none|null)',
        value, re.IGNORECASE))


# 判断字符串是否为变量引用等间接值。
def is_reference(match):
    groups = match.groupdict()
    value = groups.get('bare')
    return value is not None and bool(re.match(
        r'(?:[A-Za-z_][\w.]*[\[(]|(?:true|false|None|null)$|\||>)', value))
