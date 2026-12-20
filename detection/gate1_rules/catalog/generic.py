"""跨语言敏感字段、认证信息、私钥及启发式规则。"""
import re
from ..schema import Rule

FIELD = r'(?:[A-Za-z_][A-Za-z0-9_.-]{0,80}[_.-])?(?:api[_-]?key|auth[_-]?key|service[_-]?key|account[_-]?key|database[_-]?(?:key|pass|password)|db[_-]?(?:key|pass|password)|private[_-]?key|priv[_-]?key|client[_-]?(?:key|secret)|secret[_-]?(?:access[_-]?)?key|access[_-]?(?:key[_-]?id|key|token)|refresh[_-]?token|auth[_-]?token|session[_-]?token|password|passwd|pwd|secret|token|contraseña|contrasena|密码|密钥|令牌)(?:[_-][A-Za-z0-9_.-]{1,64})?'
FIELD = '(?:' + FIELD + r'|(?-i:[A-Za-z][A-Za-z0-9]{0,64}(?:Password|Secret|Token|ApiKey|AuthKey|PrivateKey|AccessKey|AccessToken|RefreshToken)(?:[A-Z][A-Za-z0-9]{0,32})?))'
QUOTED = r'''(?:"(?P<double>(?:\\[^\r\n]|[^"\\\r\n]){1,4096})"|'(?P<single>(?:\\[^\r\n]|[^'\\\r\n]){1,4096})'|`(?P<backtick>[^`\r\n]{1,4096})`)'''
BARE = r'''(?P<bare>(?:\$\{[^}\r\n]{1,256}\}|[^\s,;#}\]\)"'`，。；]){1,4096})'''
PREFIX = r'(?<![A-Za-z0-9_])(?P<field>' + FIELD + r''')["']?(?:\])?(?:\[[0-9]{0,6}\])?[ \t]*'''


# 构造通用敏感字段检测规则。
def generic(id, pattern, example, expected, *, group='value', validator=None, entity='CREDENTIAL'):
    return Rule(id, entity, pattern, 'suspected', .65, group, re.IGNORECASE,
                '敏感上下文或结构候选，需要后续审核', 'generic', validator, example, expected)


RULES = (
    generic('credential_assignment', PREFIX + r'(?:!==?|===?|=>|:=|=|:|：)[ \t]*@?(?:' + QUOTED + '|' + BARE + ')', 'password="demo-pass"', 'demo-pass', group='literal', validator='assignment'),
    generic('credential_reverse_comparison', QUOTED + r'[ \t]*(?:===?|!==?)[ \t]*(?P<field>' + FIELD + r')(?![A-Za-z0-9_])', '"demo-pass" == my_password', 'demo-pass', group='literal'),
    generic('credential_call', PREFIX + r'(?:\.assign)?\([ \t]*' + QUOTED, 'password.assign("demo-pass")', 'demo-pass', group='literal'),
    generic('credential_directive', PREFIX + r'[ \t]+' + QUOTED + r'[ \t]*;', 'private_key "demo-pass";', 'demo-pass', group='literal'),
    generic('credential_cli_option', r'--(?P<field>' + FIELD + r')[ \t]+(?:' + QUOTED + '|' + BARE + ')', 'tool --password "demo-pass"', 'demo-pass', group='literal', validator='assignment'),
    generic('credential_xml', r'<(?P<tag>' + FIELD + r')>[ \t]*(?P<value>[^<\r\n]{1,4096})[ \t]*</(?P=tag)>', '<password>demo-pass</password>', 'demo-pass'),
    generic('authorization', r'\bBearer[ \t]+(?P<value>[A-Za-z0-9_+/.=~\-]{8,4096})(?![A-Za-z0-9_+/.=~\-])', 'Bearer demo-token-123', 'demo-token-123', entity='AUTH_BEARER_TOKEN'),
    generic('basic_authorization', r'\bBasic[ \t]+(?P<value>[A-Za-z0-9+/]{4,4096}={0,2})(?![A-Za-z0-9+/=])', 'Basic dXNlcjpwYXNz', 'dXNlcjpwYXNz', validator='basic', entity='AUTH_BASIC_CREDENTIAL'),
    generic('connection_password', r'''\b[a-z][a-z0-9+.-]{0,32}://[^\s/:@'"<>]{1,256}:(?P<value>[^\s/@'"<>]{1,4096})@''', 'postgres://user:demo-pass@localhost/db', 'demo-pass', entity='CONNECTION_PASSWORD'),
    generic('cloudant_url', r'https?://[\w-]+:(?P<value>(?:[a-z0-9]{64}|[a-z]{24}))@[\w-]+\.cloudant\.com', 'https://user:' + 'a' * 24 + '@account.cloudant.com', 'a' * 24, entity='CLOUDANT_CREDENTIAL'),
    generic('softlayer_url', r'https?://api\.softlayer\.com/soap/v3(?:\.1)?/(?P<value>[a-z0-9]{64})(?![a-z0-9])', 'https://api.softlayer.com/soap/v3/' + 'a' * 64, 'a' * 64, entity='SOFTLAYER_API_KEY'),
    generic('jwt', r'(?<![A-Za-z0-9_.-])(?P<value>eyJ[A-Za-z0-9_=-]{1,4096}\.[A-Za-z0-9_=-]{1,8192}(?:\.[A-Za-z0-9_=-]{0,4096})?)(?![A-Za-z0-9_.=-])', 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl', 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl', validator='jwt', entity='JWT'),
    Rule('private_key', 'PRIVATE_KEY', r'(?:-----|----)[ \t]*BEGIN (?P<label>(?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED) )?PRIVATE KEY|PGP PRIVATE KEY BLOCK|SSH2 ENCRYPTED PRIVATE KEY)[ \t]*(?:-----|----)',
         category='private_keys', example='-----BEGIN RSA PRIVATE KEY-----\nYWJj\n-----END RSA PRIVATE KEY-----', expected='-----BEGIN RSA PRIVATE KEY-----\nYWJj\n-----END RSA PRIVATE KEY-----'),
    generic('putty_private_key', r'PuTTY-User-Key-File-[23]:[^\r\n]*', 'PuTTY-User-Key-File-3: ssh-ed25519', 'PuTTY-User-Key-File-3: ssh-ed25519', group=0, entity='PUTTY_PRIVATE_KEY'),
    generic('private_key_fragment', r'(?<![A-Za-z])BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?(?:PRIVATE KEY(?: BLOCK)?)(?![A-Za-z])', 'BEGIN EC PRIVATE KEY', 'BEGIN EC PRIVATE KEY', group=0, entity='PRIVATE_KEY_FRAGMENT'),
)

ENTROPY_RULES = (
    generic('hex_entropy', r'''(?P<quote>["'])(?P<value>[a-fA-F0-9]{32,256})(?P=quote)''', '"a38bc10df92e74865de2a8760bc93f14"', 'a38bc10df92e74865de2a8760bc93f14', validator='hex_entropy', entity='HIGH_ENTROPY_HEX'),
    generic('base64_entropy', r'''(?P<quote>["'])(?P<value>[A-Za-z0-9+/=_-]{24,512})(?P=quote)''', '"aZ9/qW7+eR3tY8uI6oP2sD4fG5hJ0kLm"', 'aZ9/qW7+eR3tY8uI6oP2sD4fG5hJ0kLm', validator='base64_entropy', entity='HIGH_ENTROPY_BASE64'),
)
NETWORK_RULES = (
    generic('public_ipv4', r'(?<![A-Za-z0-9_.])(?P<value>(?:[0-9]{1,3}\.){3}[0-9]{1,3})(?![A-Za-z0-9_.])', '8.8.8.8', '8.8.8.8', validator='public_ipv4', entity='PUBLIC_IPV4'),
)

RULES += (
    generic('yaml_secret_block', r'(?m)^(?P<indent>[ \t]*)(?P<field>' + FIELD + r')[ \t]*:[ \t]*[|>][+-]?[ \t]*(?:#[^\r\n]*)?\r?$', 'password: |\n  synthetic-pass', 'synthetic-pass', group=0),
)
