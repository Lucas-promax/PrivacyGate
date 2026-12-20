"""声明式本地规则，示例均为合成数据。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    id: str
    entity_type: str
    pattern: str
    status: str = 'match'
    confidence: float = 0.9
    group: str | int = 0
    flags: int = 0
    reason: str = '符合凭证外形；未验证有效性'
    category: str = 'custom'
    validator: str | None = None
    example: str = ''
    expected: str = ''


# 根据令牌模式及元数据构建规则对象。
def token(id, provider, pattern, example, *, suspected=False, validator=None):
    # ASCII 边界允许凭证紧邻中文，禁止从更长的 token 中截出合法前缀。
    return Rule(id, provider, r'(?<![A-Za-z0-9_./+\-])(?:' + pattern + r')(?![A-Za-z0-9_./+\-=])',
                'suspected' if suspected else 'match', .65 if suspected else .9,
                category=provider.split('_')[0].lower(), validator=validator,
                example=example, expected=example)


# 构建用于检测敏感字段赋值的规则对象。
def assignment(id, provider, field, value, example, expected):
    import re
    return Rule(id, provider,
                r'(?<![A-Za-z0-9_])(?:' + field + r''')["']?[ \t]*(?::=|=>|=|:|：)[ \t]*["']?(?P<value>''' + value + r''')(?![A-Za-z0-9_+/=\-])''',
                'suspected', .8, 'value', re.IGNORECASE,
                '服务商字段上下文和长度格式符合；未验证有效性',
                provider.split('_')[0].lower(), example=example, expected=expected)
