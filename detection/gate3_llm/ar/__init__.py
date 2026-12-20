"""The two-stage Adversarial Redaction method from RedacBench."""
# 导出语义隐私分析及改写相关接口。

from .redactor import AdversarialRedactor, RedactionError

__all__ = ["AdversarialRedactor", "RedactionError"]
