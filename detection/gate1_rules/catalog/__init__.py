# 汇总各类别规则，形成统一的本地检测规则目录。
from .cloud import RULES as CLOUD
from .development import RULES as DEVELOPMENT
from .services import RULES as SERVICES
from .generic import RULES as GENERIC, ENTROPY_RULES, NETWORK_RULES
from .pii import RULES as PII

BUILTIN_RULES = CLOUD + DEVELOPMENT + SERVICES + GENERIC + PII
ALL_RULES = BUILTIN_RULES + ENTROPY_RULES + NETWORK_RULES
