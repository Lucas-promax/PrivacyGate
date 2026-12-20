"""PrivacyGate 第一层本地凭证及结构化 PII 规则检测。"""
# 第一层规则检测对外接口，导出检测器及数据结构。
from .detector import RuleDetector
from .extractors import Extractor, TextExtractor
from .models import Finding, TextDocument
from .rules import ALL_RULES, BUILTIN_RULES, ENTROPY_RULES, NETWORK_RULES, Rule

__all__ = ["RuleDetector", "Extractor", "TextExtractor", "Finding", "TextDocument", "Rule", "BUILTIN_RULES", "ALL_RULES", "ENTROPY_RULES", "NETWORK_RULES"]
