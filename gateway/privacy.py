"""Request-scoped masking and policy-driven local semantic redaction."""

from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass
import json
import re
from uuid import uuid4

import httpx

from detection.gate1_rules import RuleDetector, TextDocument
from detection.gate2_ner.entities import PROMPT_TYPES
from detection.gate3_llm import AdversarialRedactor, OpenAIChatClient, RedactionError

from .config import Gate2Settings, Gate3Settings, Route
from .runtime import measure
from .memory import MAX_FIELD_CHARS, MAX_MODEL_CHARS, model_pressure
from .errors import GatewayError
from .http_json import unique_object

TOKEN = re.compile(r"\[PG_[0-9a-f]{12}_[0-9]+\]")
# Some models strip brackets from placeholders. Never pass these IDs to a tool.
TOOL_MARKER = re.compile(r"PG_[0-9a-f]{12}_[0-9]+", re.IGNORECASE | re.ASCII)
PLACEHOLDER_MARKER = re.compile(r"\[PG_[^\]\r\n]*\]", re.IGNORECASE | re.ASCII)
IGNORE_TOKENS = "Existing [PG_...] placeholders are already redacted. Exclude them from findings."
UNPLANNED = object()
detector_steps = ContextVar("preview_detector_steps", default=None)


# Only this single policy permits recovering a neutral leave request after L3.
_JOB_POLICY = re.compile(
    r"隐藏我(?:正在)?求职[、，,]参加面试或计划离职的信息(?:[，,]包括能够间接推断出这些情况的线索)?[。.]?"
)
_CONTACT = re.compile(
    rf"^(?:我叫|我的名字是|姓名[：:])\s*{TOKEN.pattern}\s*[，,]\s*"
    rf"(?:手机号(?:码)?|电话)(?:是|为|[：:])\s*{TOKEN.pattern}"
)
_LEAVE = re.compile(
    r"[，,。；;！？\n]\s*((?:请)?(?:帮我|替我|为我)给(?:我的)?(?:领导|主管|上司)写"
    r"(?:一段|一条|一则|一封)?请假(?:消息|信息|短信|邮件|申请)[。！.!]?)\s*$"
)


# 仅在指定求职隐私策略下保留联系方式和请假请求。
# 原文、改写稿和保留片段的占位符必须完全一致。
def _retain_leave_request(text: str, revised: str, policies: tuple[str, ...]) -> str:
    if len(policies) != 1 or not _JOB_POLICY.fullmatch("".join(policies[0].split())):
        return revised
    contact = _CONTACT.match(text)
    task = _LEAVE.search(text)
    if not contact or not task or not re.search(r"简历|求职|面试|终面|离职", text[contact.end():task.start()]):
        return revised
    # Copy only the two allowlisted spans. Never recover free-form reasons or dates,
    # discard other placeholders, or conceal a malformed model result.
    safe = contact.group() + "，" + task.group(1)
    markers = PLACEHOLDER_MARKER.findall(safe)
    if markers == PLACEHOLDER_MARKER.findall(text) == PLACEHOLDER_MARKER.findall(revised):
        return safe
    return revised


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    restorable: bool
    entity_type: str = "pii"


# 校验字符区间并合并重叠命中，返回统一的敏感区间列表。
def merge_spans(spans: list[Span], text_length: int) -> list[Span]:
    merged: list[Span] = []
    for span in sorted(spans, key=lambda item: (item.start, item.end)):
        if not (type(span.start) is type(span.end) is int and 0 <= span.start < span.end <= text_length):
            raise ValueError("Invalid detector span")
        if merged and span.start < merged[-1].end:
            # 重叠区间只要有一处禁止还原，合并后的整段都禁止还原。
            previous = merged.pop()
            entity_type = span.entity_type if previous.restorable and not span.restorable else previous.entity_type
            span = Span(previous.start, max(previous.end, span.end), previous.restorable and span.restorable,
                        entity_type)
        merged.append(span)
    return merged


# 根据错误类型构造可返回给客户端的隐私处理异常。
def privacy_error(code: str = "detector_unavailable") -> GatewayError:
    if code == "unsafe_content":
        return GatewayError(422, code, "Sensitive content cannot be safely changed in this field.")
    return GatewayError(503, code, "A required privacy check did not produce a usable result.")


class RemoteNER:
    # 保存本地实体检测服务的连接配置。
    def __init__(self, client: httpx.Client, settings: Gate2Settings):
        self.client = client
        self.settings = settings

    # 将文本交给本地 NER 服务，返回原文中的实体区间。
    def detect(self, text: str) -> list[Span]:
        if len(text) > MAX_FIELD_CHARS or model_pressure():
            raise privacy_error()
        response = self.client.post(
            self.settings.url.rstrip("/") + "/detect", json={"text": text},
            timeout=self.settings.timeout,
        )
        response.raise_for_status()
        findings = response.json()["findings"]
        if not isinstance(findings, list):
            raise ValueError("Invalid NER response")
        return [Span(item["start"], item["end"], True, item.get("entity_type", "pii")) for item in findings]


class PrivacyEngine:
    # 组合规则检测、实体识别和语义改写三个阶段。
    def __init__(self, rules, ner, redactor):
        self.rules = rules
        self.ner = ner
        self.redactor = redactor
        self.local_gate3 = True

    # 根据检测器配置构造三层隐私检测引擎。
    @classmethod
    def configured(cls, client, gate2: Gate2Settings, gate3: Gate3Settings):
        redactor = AdversarialRedactor(
            OpenAIChatClient(
                base_url=gate3.base_url, model=gate3.model, timeout=gate3.timeout,
            ),
            placeholder_pattern=TOKEN,
            skip_unchanged=True,
        )
        return cls(RuleDetector(), RemoteNER(client, gate2), redactor)

    # 在原文上执行 Gate 1 规则检测，按路由决定是否追加 Gate 2 实体检测。
    # 结构字段只走规则检测。返回按位置排序、互不重叠的字符区间。
    def spans(self, text: str, route: Route, counts: Counter, *, structural: bool = False,
              report=None, phase="detect") -> list[Span]:
        if not text.strip():
            return []
        steps = detector_steps.get()
        step = None
        try:
            if steps is not None:
                step = {"stage": "gate1", "phase": phase, "input": text}
                steps.append(step)
            placeholders = [match.span() for match in TOKEN.finditer(text)]
            with measure("gate1"):
                hits = [
                    hit for hit in self.rules.detect(TextDocument("payload", text))
                    if not any(start <= hit.start < hit.end <= end for start, end in placeholders)
                ]
            counts["gate1"] += len(hits)
            spans = [Span(hit.start, hit.end, hit.category == "pii", hit.entity_type.lower()) for hit in hits]
            if step is not None:
                step["hits"] = [{"value": text[span.start:span.end], "range": [span.start, span.end],
                                 "type": span.entity_type} for span in spans]
            if report:
                report("gate1", spans)
            if route.gate2 and not structural:
                # 用等长空格遮住占位符，UIE 返回的字符位置仍可直接用于原文。
                ner_text = TOKEN.sub(lambda match: " " * len(match[0]), text)
                if steps is not None:
                    step = {"stage": "gate2", "phase": phase, "input": ner_text}
                    steps.append(step)
                with measure("gate2"):
                    ner = self.ner.detect(ner_text) if ner_text.strip() else []
                # UIE can return the prompt label itself once its value is masked.
                ner = [span for span in ner if not (
                    type(span.start) is type(span.end) is int
                    and 0 <= span.start < span.end <= len(text)
                    and text[span.start:span.end] in PROMPT_TYPES
                    and any(span.end <= start and not text[span.end:start].strip(" \t:：")
                            for start, _ in placeholders)
                )]
                counts["gate2"] += len(ner)
                if step is not None:
                    step["hits"] = [{"value": text[span.start:span.end], "range": [span.start, span.end],
                                     "type": span.entity_type} for span in ner]
                if report:
                    report("gate2", ner)
                spans.extend(ner)
            return merge_spans(spans, len(text))
        except Exception:
            if step is not None:
                step["error"] = "detector_error"
            raise privacy_error() from None

    # 根据路由的语义规则分析文本，返回语义隐私线索。
    def analyze(self, text: str, route: Route) -> str | None:
        if self.local_gate3 and (len(text) > MAX_FIELD_CHARS or model_pressure()
                                 or len(text) + sum(map(len, route.gate3_policies)) > MAX_MODEL_CHARS):
            raise privacy_error("gate3_error")
        try:
            with measure("gate3"):
                findings = self.redactor.analyze(text, (*route.gate3_policies, IGNORE_TOKENS))
        except RedactionError:
            raise privacy_error("gate3_error") from None
        if not isinstance(findings, str) or not findings.strip():
            raise privacy_error("invalid_analysis")
        return None if findings.strip().casefold() == "- none" else findings

    # 让语义模型按隐私线索改写已脱敏的文本。
    # 空稿、原文照抄、占位符变化或复查仍有命中时，均判定改写失败。
    def redact(self, text: str, findings: str, route: Route, *, diagnostics=None) -> str:
        if diagnostics is not None:
            diagnostics.update(candidate=None, result="model_error", hits={})
        if self.local_gate3 and (len(text) + len(findings) > MAX_MODEL_CHARS or model_pressure()):
            raise privacy_error("gate3_error")
        try:
            with measure("gate3"):
                revised = self.redactor.rewrite(text, findings)
        except RedactionError:
            raise privacy_error("gate3_error") from None
        if isinstance(revised, str):
            revised = _retain_leave_request(text, revised, route.gate3_policies)
        if diagnostics is not None and isinstance(revised, str):
            diagnostics["candidate"] = revised
        if not isinstance(revised, str) or not revised.strip():
            result = "empty"
        elif revised == text:
            result = "unchanged"
        # 允许调整语序，但每个占位符及其出现次数必须保持一致。
        elif Counter(PLACEHOLDER_MARKER.findall(text)) != Counter(PLACEHOLDER_MARKER.findall(revised)):
            result = "placeholders_changed"
        else:
            counts = Counter()
            if diagnostics is not None:
                diagnostics["result"] = "recheck_error"
            # 改写可能引入新的敏感信息，发送前再检查一次。
            remaining = self.spans(revised, route, counts, phase="recheck")
            result = "sensitive_content" if remaining else "passed"
            if diagnostics is not None:
                diagnostics["hits"] = dict(counts)
        if diagnostics is not None:
            diagnostics["result"] = result
        if result != "passed":
            raise privacy_error("invalid_rewrite")
        return revised


class PrivacyContext:
    # 为一轮请求建立独立的检测统计和双向映射。
    # tokens 用于脱敏，restore_values 只保存允许回填的原值。
    def __init__(self, engine: PrivacyEngine, route: Route,
                 restore_values: dict[str, str] | None = None, entity_types: dict[str, str] | None = None,
                 *, trace=None, rewrite_diagnostics=None, file_edits=False):
        self.file_edits = file_edits and route.restore_pii
        # 文件编辑只允许还原本次发给模型的占位符，即使会话里还有更早的映射。
        self.issued = set()
        self.engine = engine
        self.route = route
        self.counts = Counter(gate1=0, gate2=0, gate3=0)
        self.entities = Counter()
        self.prefix = uuid4().hex[:12]
        self.restore_values = dict(restore_values or {})
        self.entity_types = dict(entity_types or {})
        self.tokens = {value: token for token, value in self.restore_values.items()}
        self.nonrestorable: set[str] = set()
        self.trace = trace
        self.rewrite_diagnostics = rewrite_diagnostics

    # 为敏感值生成占位符，并维护本次请求的映射信息。
    def _token(self, value: str, restorable: bool, entity_type: str) -> str:
        if value not in self.tokens:
            self.tokens[value] = f"[PG_{self.prefix}_{len(self.tokens) + 1}]"
        token = self.tokens[value]
        # 同一值一旦命中不可还原的规则，后续即使识别为个人信息也禁止还原。
        if not restorable:
            self.nonrestorable.add(token)
            self.restore_values.pop(token, None)
            self.entity_types.pop(token, None)
        elif token not in self.nonrestorable:
            self.restore_values[token] = value
            self.entity_types.setdefault(token, entity_type)
        if self.trace:
            self.trace.tokens[token] = entity_type
        return token

    # 按敏感区间替换原文，返回脱敏后的字符串。
    def _mask(self, text: str, spans: list[Span], *, outgoing: bool) -> str:
        # 按原文坐标依次拼接，前一次替换的长度变化不会影响后续区间。
        parts = []
        cursor = 0
        for span in spans:
            parts.append(text[cursor:span.start])
            token = self._token(text[span.start:span.end], outgoing and span.restorable, span.entity_type)
            if outgoing:
                self.issued.add(token)
            parts.append(token)
            cursor = span.end
        return "".join((*parts, text[cursor:]))

    # 递归分析结构化数据中的字符串，返回与输入结构对应的语义检测结果。
    def _semantic_plan(self, value):
        if isinstance(value, str):
            return self._analyze(value, "tool_output")
        if isinstance(value, list):
            return [self._semantic_plan(item) for item in value]
        if isinstance(value, dict):
            return {key: self._semantic_plan(item) for key, item in value.items()}
        return None

    # 分析非空文本中的语义隐私线索，并更新命中计数及调试记录。
    def _analyze(self, text: str, kind: str) -> str | None:
        findings = self.engine.analyze(text, self.route) if text.strip() else None
        self.counts["gate3"] += int(findings is not None)
        if self.trace and findings is not None:
            self.trace.hit("gate3", f"outgoing/{kind}", findings)
        return findings

    # 将检测命中记录到调试跟踪中。
    def _report_spans(self, text, field, gate, spans):
        for span in spans:
            self.trace.hit(gate, field, text[span.start:span.end], span.entity_type, span.restorable,
                           offset=(span.start, span.end))

    # 检查指定类型字段中的敏感区间。
    def _detect(self, text, kind, outgoing):
        field = f"{'outgoing' if outgoing else 'incoming'}/{kind}"
        options = {"structural": kind == "metadata", "phase": "metadata" if kind == "metadata" else "detect"}
        if self.trace:
            options["report"] = lambda gate, spans: self._report_spans(text, field, gate, spans)
        spans = self.engine.spans(text, self.route, self.counts, **options)
        self.entities.update(span.entity_type for span in spans)
        if kind != "metadata" and self.tokens:
            known = self._known_spans(text)
            if self.trace:
                self._report_spans(text, field, "known_mapping", known)
            spans = merge_spans(spans + known, len(text))
        return spans

    # 递归处理结构化数据中的字符串值。
    def _structured_values(self, value, plan, *, outgoing: bool):
        if isinstance(value, str):
            return self.transform(value, "user", outgoing=outgoing, findings=plan)
        if isinstance(value, list):
            plans = plan if plan is not None else [None] * len(value)
            return [self._structured_values(item, findings, outgoing=outgoing)
                    for item, findings in zip(value, plans)]
        if isinstance(value, dict):
            for key in value:
                self.transform(key, "tool_arguments", outgoing=outgoing)
            return {key: self._structured_values(item, plan[key] if plan is not None else None, outgoing=outgoing)
                    for key, item in value.items()}
        return value

    # 对语义分析结果中的已知敏感值进行替换。
    def _mask_findings(self, findings: str):
        # 先替换长值，避免短值是长值的一部分时留下敏感片段。
        for original in sorted(self.tokens, key=len, reverse=True):
            findings = findings.replace(original, self.tokens[original])
        spans = self.engine.spans(findings, self.route, Counter(), structural=True, phase="mask_findings")
        for span in reversed(spans):
            findings = findings[:span.start] + "[REDACTED]" + findings[span.end:]
        return findings

    # 查找文本中已经建立映射的敏感值位置。
    def _known_spans(self, text: str) -> list[Span]:
        # Earlier messages may have identified a value that a later field repeats without its original context.
        placeholders = [match.span() for match in TOKEN.finditer(text)]
        spans = []
        for original, token in self.tokens.items():
            for match in re.finditer(re.escape(original), text):
                start, end = match.span()
                if not any(start < right and left < end for left, right in placeholders):
                    spans.append(Span(start, end, token in self.restore_values, self.entity_types.get(token, "pii")))
        return spans

    # 校验工具参数，默认只允许原样传递安全的 JSON。
    # 启用文件编辑后，写入内容和替换文本可回填本轮占位符，路径仍需单独校验。
    def tool_arguments(self, name, raw, *, outgoing):
        # Only opted-in file text can be substituted. A path, shell command or
        # unknown schema must never acquire a new meaning during restoration.
        fields = {"write_file": ("content",), "replace_text": ("old", "new")}.get(name)
        if not self.file_edits or not fields:
            return self.transform(raw, "tool_arguments", outgoing=outgoing)
        try:
            args = json.loads(raw, object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            raise privacy_error("unsafe_content") from None
        if (not isinstance(args, dict) or args.keys() != {"path", *fields}
                or not all(isinstance(item, str) for item in args.values())):
            raise privacy_error("unsafe_content")
        self._check_arguments(args["path"], outgoing=outgoing)
        if outgoing:
            # Re-mask local history, including values without their original label.
            for field in fields:
                args[field] = self.transform(args[field], "assistant", outgoing=True)
        else:
            for field in fields:
                value = args[field]
                for token in TOKEN.findall(value):
                    if token not in self.issued or token not in self.restore_values:
                        raise privacy_error("unsafe_content")
                # Validate the decoded, still-masked content, including damaged
                # markers. Restore only after validation, then JSON-encode once.
                self._check_arguments(TOKEN.sub(" ", value), outgoing=False)
                args[field] = self.restore(value)
        return json.dumps(args, ensure_ascii=False)

    # 递归检查解码后的工具参数内容。
    def _check_arguments(self, value, *, outgoing: bool):
        if isinstance(value, str):
            if self._reject_marker(value, outgoing):
                raise privacy_error("unsafe_content")
            known = self._known_spans(value)
            if self.trace:
                direction = "outgoing" if outgoing else "incoming"
                self._report_spans(value, f"{direction}/tool_arguments", "known_mapping", known)
            if known or self._detect(value, "tool_arguments", outgoing):
                raise privacy_error("unsafe_content")
        elif isinstance(value, list):
            for item in value:
                self._check_arguments(item, outgoing=outgoing)
        elif isinstance(value, dict):
            for key, item in value.items():
                self._check_arguments(key, outgoing=outgoing)
                self._check_arguments(item, outgoing=outgoing)

    # 检查字段中不允许传递的占位符标记。
    def _reject_marker(self, text, outgoing):
        marker = None if outgoing else (PLACEHOLDER_MARKER.search(text) or TOOL_MARKER.search(text))
        if marker and self.trace:
            self.trace.hit("placeholder", "incoming/tool_arguments", marker[0])
        return marker is not None

    # 按字段类型和传输方向处理单段文本。
    # 用户消息和工具结果可以脱敏，工具参数和元数据命中时直接阻断。
    # 启用语义策略时，先分析原文，再脱敏和改写。
    def transform(self, text: str, kind: str, *, outgoing: bool, findings=UNPLANNED) -> str:
        structure = None
        if kind == "tool_output":
            try:
                parsed = json.loads(text)
                if isinstance(parsed, (dict, list)):
                    structure = parsed
            except (ValueError, RecursionError):
                pass

        # 先对原文提取语义线索，再用脱敏后的文本和线索执行改写。
        semantic = outgoing and self.route.gate3_policies and kind in {"user", "tool_output"}
        plan = self._semantic_plan(structure) if semantic and structure is not None else None
        if findings is UNPLANNED:
            findings = self._analyze(text, kind) if semantic and structure is None else None

        if kind == "tool_arguments" and self._reject_marker(text, outgoing):
            raise privacy_error("unsafe_content")
        spans = self._detect(text, kind, outgoing)
        if self.route.on_sensitive == "block" and (spans or findings is not None):
            raise GatewayError(422, "privacy_blocked", "Sensitive content was blocked by the selected route.")
        if kind in {"tool_arguments", "metadata"}:
            if spans:
                raise privacy_error("unsafe_content")
            if kind == "tool_arguments" and "\\" in text and text.lstrip().startswith("{"):
                # Inspect decoded strings when JSON escapes could hide content from the first pass.
                try:
                    arguments = json.loads(text)
                except (ValueError, RecursionError):
                    return text
                self._check_arguments(arguments, outgoing=outgoing)
            return text

        text = self._mask(text, spans, outgoing=outgoing)
        if structure is not None:
            try:
                revised = json.loads(text)
                # 只允许字符串值改变，键名、数组长度和其他值必须保持一致。
                if not same_shape(structure, revised):
                    raise ValueError("Mask changed structure")
                revised_values = self._structured_values(revised, plan, outgoing=outgoing)
            except (ValueError, RecursionError):
                raise privacy_error("unsafe_content") from None
            return json.dumps(revised_values, ensure_ascii=False)

        if findings is not None:
            text = self.engine.redact(text, self._mask_findings(findings), self.route,
                                      diagnostics=self.rewrite_diagnostics)
        return text

    # 根据本地映射还原文本中的可恢复占位符。
    def restore(self, text: str) -> str:
        if not self.route.restore_pii:
            return text

        # 仅替换当前映射中可还原的占位符。
        def replace(match):
            token = match[0]
            if self.trace and token in self.restore_values:
                self.trace.tokens[token] = self.entity_types.get(token, "pii")
            return self.restore_values.get(token, token)

        return TOKEN.sub(replace, text)


# 递归比较 JSON 数据结构，允许字符串值改变并检查其余结构和值。
def same_shape(before, after) -> bool:
    if type(before) is not type(after):
        return False
    if isinstance(before, dict):
        return before.keys() == after.keys() and all(same_shape(before[key], after[key]) for key in before)
    if isinstance(before, list):
        return len(before) == len(after) and all(same_shape(left, right) for left, right in zip(before, after))
    return isinstance(before, str) or before == after
