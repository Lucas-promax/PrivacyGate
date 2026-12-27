"""Local structure checks for structured PII."""

import re
from datetime import date

PHONE_EXTENSION = r'[ \t]*(?:ext\.?|extension|x|分机(?:号)?|转)[ \t]*[:：]?[ \t]*[0-9]{1,6}'
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)


# 校验中国居民身份证号码的结构及校验位。
def cn_resident_id(value):
    if not re.fullmatch(r'[1-9][0-9]{16}[0-9Xx]', value) or value[14:17] == '000':
        return False
    try:
        date(int(value[6:10]), int(value[10:12]), int(value[12:14]))
    except ValueError:
        return False
    checksum = sum(int(digit) * weight for digit, weight in zip(value[:17], _ID_WEIGHTS))
    return value[-1].upper() == '10X98765432'[checksum % 11]


# 校验电话号码结构。
def _phone(value, *, international):
    core = re.sub(PHONE_EXTENSION + '$', '', value, flags=re.IGNORECASE)
    # 排除日期和 IPv4 地址，避免仅凭数字长度误判为电话。
    if re.fullmatch(r'[0-9]{1,4}[.-][0-9]{1,2}[.-][0-9]{1,4}', core):
        return False
    if re.fullmatch(r'(?:[0-9]{1,3}\.){3}[0-9]{1,3}', core):
        return False
    digits = re.sub(r'[^0-9]', '', core)
    if core.startswith('+') or digits.startswith('00'):
        if not core.startswith('+'):
            digits = digits[2:]
        return 7 <= len(digits) <= 15 and digits[0] != '0'
    return not international and 7 <= len(digits) <= 15


# 提取银行卡号码中用于校验的数字。
def _card_digits(value):
    return re.sub(r'[^0-9]', '', value)


# 判断银行卡号的数字长度和字符多样性是否符合初步条件。
def bank_card_context(value):
    digits = _card_digits(value)
    return 13 <= len(digits) <= 19 and len(set(digits)) > 1


# 校验银行卡号长度和 Luhn 校验位。
def bank_card_pan(value):
    digits = _card_digits(value)
    if not bank_card_context(value) or cn_resident_id(digits):
        return False
    if not digits.startswith(('4', '51', '52', '53', '54', '55', '34', '37', '60', '62', '65')):
        if not 2221 <= int(digits[:4]) <= 2720:
            return False
    total = 0
    # 从右侧校验位开始，每隔一位将数字翻倍，超过 9 时减 9。
    for index, digit in enumerate(reversed(digits)):
        number = int(digit) * (2 if index % 2 else 1)
        total += number - 9 if number > 9 else number
    return total % 10 == 0


# 校验已匹配邮箱的本地部分、域及总长度。
def email_address(value):
    local, domain = value.rsplit('@', 1)
    return len(local) <= 64 and len(domain) <= 253 and len(value) <= 254


PII_VALIDATORS = {
    'phone_international': lambda value: _phone(value, international=True),
    'phone_context': lambda value: _phone(value, international=False),
    'cn_resident_id': cn_resident_id,
    'bank_card_context': bank_card_context,
    'bank_card_pan': bank_card_pan,
    'email_address': email_address,
    'cn_vehicle_plate': lambda value: any(char.isascii() and char.isdigit() for char in value),
}
