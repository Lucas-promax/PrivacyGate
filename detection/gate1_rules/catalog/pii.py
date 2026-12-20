"""结构化个人信息规则，匹配区间始终指向原文。"""

import re

from ..pii_validators import PHONE_EXTENSION
from ..schema import Rule

LEFT = r'(?<![A-Za-z0-9_+])'
RIGHT = r'(?![A-Za-z0-9_])'
DIGIT_END = RIGHT + r'(?![ \t\u00a0\u202f.\-][0-9])'
SEPARATOR = r'[ \t\u00a0\u202f.\-]?'
EXTENSION = '(?:' + PHONE_EXTENSION + ')?'
PHONE_BODY = r'(?:[(（][0-9]{1,5}[)）][ \t]*)?[0-9](?:' + SEPARATOR + r'(?:[(（][0-9]{1,5}[)）][ \t]*)?[0-9]){5,14}'
LABEL_END = r'''["']?[ \t]*(?:[:：=][ \t]*)?["']?'''
PHONE_FIELDS = (
    r'(?<![A-Za-z0-9_])(?:手机号(?:码)?|移动电话|手机|联系(?:电话|方式)|电话(?:号码)?|'
    r'phone(?:[_ -]?number)?|mobile(?:[_ -]?number)?|telephone|tel)'
)
CARD_FIELDS = (
    r'(?<![A-Za-z0-9_])(?:银行卡(?:号)?|信用卡(?:号)?|借记卡(?:号)?|储蓄卡(?:号)?|卡号|'
    r'(?:bank|credit|debit)[_ -]?card(?:[_ -]?number)?|card[_ -]?number|pan)'
)
CARD_BODY = r'[0-9](?:[ \t\u00a0\u202f\-]?[0-9]){12,18}'
PROVINCE = '[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]'
PLATE_HEAD = PROVINCE + r'[A-HJ-NP-Z][·・ \t]?'
PLATE_CHAR = '[A-HJ-NP-Z0-9]'
EMAIL_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~\-]"
DNS_LABEL = r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'


# 构造带个人信息类型及校验条件的规则。
def pii(rule_id, entity_type, pattern, example, expected, reason, *, validator=None, suspected=False):
    return Rule(rule_id, entity_type, pattern, 'suspected' if suspected else 'match',
                .65 if suspected else .9, 'value', re.IGNORECASE, reason, 'pii',
                validator=validator, example=example, expected=expected)


RULES = (
    pii('cn_name_context', 'PERSON',
        r'(?:负责人(?:的?姓名)?|联系人(?:的?姓名)?|姓名)[ \t]*'
        r'(?:(?:更正|修改|更新|替换|变更|改)(?:为|成)|是|为|[:：=])[ \t]*[“「"]?'
        r'(?P<value>[一-鿿]{2,4})(?=$|[\s，。；、！？,.!?;”」"<])',
        '请把项目负责人改为王小明。', '王小明', '明确姓名字段或负责人变更指令', suspected=True),
    pii('phone_international', 'PHONE',
        LEFT + r'(?P<value>\+' + PHONE_BODY + EXTENSION + ')' + DIGIT_END,
        '联系 +44 7700 900123', '+44 7700 900123', '国际电话号码外形候选',
        validator='phone_international', suspected=True),
    pii('phone_context', 'PHONE',
        PHONE_FIELDS + r'(?:[ \t]*(?:是|为))?' + LABEL_END + r'(?P<value>(?:\+)?' + PHONE_BODY + EXTENSION + ')' + DIGIT_END,
        'phone: 07700 900123 ext. 42', '07700 900123 ext. 42', '电话字段与号码外形符合',
        validator='phone_context', suspected=True),
    pii('phone_cn_mobile', 'PHONE',
        LEFT + r'(?P<value>1[3-9][0-9](?:[ \t-]?[0-9]{4}){2}' + EXTENSION + ')' + DIGIT_END,
        '联系138 0000 0000', '138 0000 0000', '中国大陆手机号外形符合'),
    pii('phone_nanp_formatted', 'PHONE',
        LEFT + r'(?P<value>(?:\([2-9][0-9]{2}\)[ \t]*|[2-9][0-9]{2}[ .-])'
        r'[2-9][0-9]{2}[ .-][0-9]{4}' + EXTENSION + ')' + DIGIT_END,
        '联系 (202) 555-0123', '(202) 555-0123', '北美编号计划电话外形符合',
        suspected=True),
    pii('cn_resident_id', 'ID_NUMBER',
        LEFT + r'(?P<value>[1-9][0-9]{16}[0-9X])' + RIGHT,
        '身份证11010519491231002X', '11010519491231002X', '中国大陆居民身份证日期及校验位符合',
        validator='cn_resident_id'),
    pii('bank_card_pan', 'BANK_CARD',
        LEFT + r'(?P<value>' + CARD_BODY + ')' + DIGIT_END,
        '卡 4111 1111 1111 1111', '4111 1111 1111 1111', '常见支付卡前缀及 Luhn 校验符合',
        validator='bank_card_pan', suspected=True),
    pii('bank_card_context', 'BANK_CARD',
        CARD_FIELDS + LABEL_END + r'(?P<value>' + CARD_BODY + ')' + DIGIT_END,
        '银行卡号：4111111111111112', '4111111111111112', '银行卡字段与长度符合',
        validator='bank_card_context', suspected=True),
    pii('email_address', 'EMAIL',
        r'(?<![A-Za-z0-9.!#$%&\'*+/=?^_`{|}~@\-])(?P<value>'
        + EMAIL_ATOM + r'{1,64}(?:\.' + EMAIL_ATOM + r'{1,64})*@' + DNS_LABEL
        + r'(?:\.' + DNS_LABEL + r')*\.(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9-]{1,59}))'
        + r'(?![A-Za-z0-9_@-]|\.[A-Za-z0-9_.-])',
        '邮箱 demo+tag@example.com。', 'demo+tag@example.com', '常见邮箱地址结构符合',
        validator='email_address'),
    pii('cn_vehicle_plate', 'LICENSE_PLATE',
        LEFT + r'(?P<value>' + PLATE_HEAD + r'(?:' + PLATE_CHAR + r'{5}|'
        r'[DF]' + PLATE_CHAR + r'[0-9]{4}|[0-9]{5}[DF]))' + RIGHT,
        '粤B·D12345', '粤B·D12345', '中国大陆常见民用机动车号牌外形符合',
        validator='cn_vehicle_plate'),
    pii('cn_vehicle_plate_context', 'LICENSE_PLATE',
        r'(?:车牌(?:号码|号)?|机动车号牌|号牌|名下车辆)' + LABEL_END + r'(?P<value>'
        + PROVINCE + r'[A-Z][·・ \t]?[A-Z0-9]{5})' + RIGHT,
        '车牌号：粤BIO123', '粤BIO123', '车牌字段与省份前缀符合，格式需复核',
        suspected=True),
)
