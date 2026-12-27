"""纯本地结构校验；返回依据，不以网络检查凭证是否有效。"""
import base64
import binascii
import ipaddress
import json
import math
import re
from collections import Counter

from .pii_validators import PII_VALIDATORS

VALIDATORS = {None, 'assignment', 'jwt', 'basic', 'hex_entropy', 'base64_entropy', 'public_ipv4', *PII_VALIDATORS}


# 计算输入字符串的字符信息熵。
def entropy(value):
    return -sum((n / len(value)) * math.log2(n / len(value)) for n in Counter(value).values()) if value else 0


# 解码 Base64 数据，供规则结构校验使用。
def decode64(value, url=False):
    if len(value.rstrip('=')) % 4 == 1:
        raise ValueError('invalid base64 length')
    return base64.b64decode(value + '=' * (-len(value) % 4), altchars=b'-_' if url else None, validate=True)


def validate(name, value):
    """(保留候选, 状态, 说明)，无状态覆盖时返回 None。"""
    if name is None or name == 'assignment':
        return True, None, None
    if name in PII_VALIDATORS:
        return PII_VALIDATORS[name](value), None, None
    if name == 'jwt':
        try:
            parts = value.split('.')
            header, payload = parts[:2]
            signature = parts[2] if len(parts) == 3 else ''
            header_obj = json.loads(decode64(header, True))
            payload_obj = json.loads(decode64(payload, True))
            if not isinstance(header_obj, dict) or not isinstance(payload_obj, dict) or not isinstance(header_obj.get('alg'), str):
                raise ValueError('JWT header')
            if signature:
                decode64(signature, True)
            elif header_obj['alg'] != 'none':
                raise ValueError('missing signature')
            return True, 'match', 'JWT header/payload 为 JSON 且结构可解码；未验证签名'
        except (ValueError, UnicodeError, binascii.Error):
            return True, 'suspected', 'JWT 外形但结构校验失败，保留可疑候选'
    if name == 'basic':
        try:
            if b':' not in decode64(value):
                raise ValueError('missing separator')
            return True, 'match', 'Basic 认证可解码且包含用户名/密码分隔符；未验证有效性'
        except (ValueError, binascii.Error):
            return True, 'suspected', 'Basic 外形但结构校验失败'
    if name in {'hex_entropy', 'base64_entropy'}:
        if len(set(value.lower())) < 6 or value.isdigit():
            return False, None, None
        # 纯十六进制串交给专门的熵规则，避免重复报告。
        if name == 'base64_entropy' and re.fullmatch(r'[a-fA-F0-9]+', value):
            return False, None, None
        limit = 3.0 if name == 'hex_entropy' else 4.5
        score = entropy(value)
        return score > limit, 'suspected', f'高熵候选 H={score:.3f} > {limit}；可能为哈希或非敏感随机值'
    if name == 'public_ipv4':
        try:
            ip = ipaddress.IPv4Address(value)
            return ip.is_global and not ip.is_multicast, 'suspected', '公网 IPv4；基础设施信息，不一定是秘密'
        except ipaddress.AddressValueError:
            return False, None, None
    raise ValueError('未知校验器: ' + name)

