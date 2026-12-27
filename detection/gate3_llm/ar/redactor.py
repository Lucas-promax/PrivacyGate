"""Apply one or more complete rounds of RedacBench Adversarial Redaction."""

import json
import re
from collections.abc import Sequence
from typing import Protocol

from ..openai_compat import ChatCompletionError
from .prompts import ANALYZE, REWRITE, REWRITE_PARTS, TASK_GUIDANCE


# Keep a leading separator with its clause, and terminal punctuation with the
# final clause. Do not split numbers, or turn runs of punctuation into many parts.
_CLAUSE = re.compile(r"(?<=[^，。！？；,;!?\n])(?!(?<=\d),\d)(?=[，。！？；,;!?\n](?![，。！？；,;!?\n]|\s*$))")


# 给占位符之间的子句编号，记录每段对应的编号顺序。
def _split_parts(gaps):
    parts, groups = {}, []
    for gap in gaps:
        keys = []
        for clause in _CLAUSE.split(gap):
            key = f"p{len(parts)}"
            parts[key] = clause
            keys.append(key)
        groups.append(keys)
    return parts, groups


class RedactionError(RuntimeError):
    """An AR stage failed to produce a usable result."""


class _ChatClient(Protocol):
    # 约定语义模型客户端的文本生成接口。
    def complete(self, *, system: str, user: str, max_tokens: int) -> str: ...


class AdversarialRedactor:
    # 初始化语义分析与改写使用的模型客户端。
    def __init__(
        self, client: _ChatClient, *, analysis_tokens: int = 512, rewrite_tokens: int = 2048,
        rewrite_guidance: str = "", skip_unchanged: bool = False,
        placeholder_pattern: re.Pattern[str] | None = None,
    ):
        if any(type(limit) is not int or limit < 1 for limit in (analysis_tokens, rewrite_tokens)):
            raise ValueError("token limits must be positive integers")
        if placeholder_pattern and placeholder_pattern.groups:
            raise ValueError("placeholder pattern must not contain capturing groups")
        self._client = client
        self._analysis_tokens = analysis_tokens
        self._rewrite_tokens = rewrite_tokens
        self._rewrite_system = f"{REWRITE}\n{rewrite_guidance}" if rewrite_guidance else REWRITE
        self._placeholder_pattern = placeholder_pattern
        self._skip_unchanged = skip_unchanged

    # 根据隐私策略分析原文，返回检测到的隐私线索。
    def analyze(self, text: str, policies: Sequence[str], *, iteration: int = 1) -> str:
        try:
            return self._client.complete(
                system=f"{ANALYZE}\n{TASK_GUIDANCE}" if self._placeholder_pattern else ANALYZE,
                user=json.dumps({"policies": list(policies), "text": text}, ensure_ascii=False),
                max_tokens=self._analysis_tokens,
            )
        except ChatCompletionError as error:
            raise RedactionError(f"AR round {iteration} analysis failed: {error}") from None

    # 根据隐私线索改写文本。无占位符时直接读取模型生成的正文。
    # 有占位符时只让模型选择保留的子句，由本地代码按原顺序组装结果。
    def rewrite(self, text: str, findings: str, *, iteration: int = 1) -> str:
        pattern = self._placeholder_pattern
        tokens = pattern.findall(text) if pattern else []
        # Keep opaque identifiers out of generation. Only the application can reinsert them.
        if pattern and tokens:
            # 按占位符切分原文，再为每段中的子句编号。模型只选择要保留的编号。
            parts, groups = _split_parts(pattern.split(text))
            fields = {"inferred_sensitive_information": pattern.sub("[REDACTED]", findings),
                      "parts": parts, "placeholder_after": [keys[-1] for keys in groups[:-1]]}
        else:
            fields = {"inferred_sensitive_information": findings, "text": text}
        try:
            response = self._client.complete(
                system=REWRITE_PARTS if tokens else self._rewrite_system,
                user=json.dumps(fields, ensure_ascii=False),
                max_tokens=self._rewrite_tokens,
            )
        except ChatCompletionError as error:
            raise RedactionError(f"AR round {iteration} rewrite failed: {error}") from None

        try:
            result = json.loads(response)
        except (ValueError, RecursionError):
            raise RedactionError(f"AR round {iteration} rewrite returned invalid JSON") from None
        if tokens:
            keep = result.get("keep") if isinstance(result, dict) else None
            if (not isinstance(keep, list) or result.keys() != {"keep"}
                    or not all(isinstance(key, str) and key in parts for key in keep)):
                raise RedactionError(f"AR round {iteration} rewrite returned invalid parts")
            retained = set(keep)
            output = []
            # 按原文顺序拼回子句，在相邻两段之间插回原占位符。
            for i, keys in enumerate(groups):
                if i:
                    output.append(tokens[i - 1])
                kept = "".join(parts[key] for key in keys if key in retained)
                if kept:
                    if not i and keys[0] not in retained:
                        kept = kept.lstrip("，。！？；,;!? \n")
                    output.append(kept)
                elif parts[keys[0]] and 0 < i < len(tokens):
                    # Separate restored values when their connecting text was removed.
                    output.append(" ")
            return "".join(output)
        if not isinstance(result, dict) or result.keys() != {"text"} or not isinstance(result["text"], str):
            raise RedactionError(f"AR round {iteration} rewrite must return a single text field")
        return result["text"]

    # 按指定轮数执行语义分析及改写，返回最终脱敏文本。
    def redact(self, text: str, policies: str | Sequence[str], *, iterations: int = 1) -> str:
        """Return the final rewrite. Each round analyzes the previous round's text."""
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if type(iterations) is not int or iterations < 1:
            raise ValueError("iterations must be a positive integer")
        policy_list = [policies] if isinstance(policies, str) else list(policies)
        if not policy_list or any(not isinstance(policy, str) or not policy.strip() for policy in policy_list):
            raise ValueError("at least one non-blank policy is required")

        for iteration in range(1, iterations + 1):
            if not text.strip():
                break
            findings = self.analyze(text, policy_list, iteration=iteration)
            if self._skip_unchanged and findings.strip().casefold() == "- none":
                break
            text = self.rewrite(text, findings, iteration=iteration)
        return text
