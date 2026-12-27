"""Run a local text preview with the same privacy stages as model requests."""

from collections import OrderedDict
from threading import Lock
from time import monotonic
from uuid import uuid4
from detection.gate3_llm.openai_compat import completion_observer

from .config import Route
from .debug import Trace
from .demo_models import selected_gateway
from .errors import GatewayError, invalid
from .memory import MAX_FIELD_CHARS, model_pressure, uses_local_detector
from .privacy import PrivacyContext, detector_steps


class PrivacyPreview:
    # 按登录会话保存短期预览映射。
    def __init__(self):
        self._contexts = OrderedDict()
        self._lock = Lock()

    # 清理过期的预览上下文。
    def _prune(self):
        now = monotonic()
        while self._contexts and next(iter(self._contexts.values()))[0] <= now:
            self._contexts.popitem(last=False)

    # 加锁清除过期预览。
    def prune(self):
        with self._lock:
            self._prune()

    # 清除指定账号的预览记录。
    def clear(self, login):
        with self._lock:
            self._contexts.pop(login, None)

    # 校验预览请求中的文本字段。
    @staticmethod
    def _text(text):
        if not isinstance(text, str) or not 1 <= len(text) <= 8000 or not text.strip():
            raise invalid("Preview text must contain 1–8000 characters.")
        return text

    # 用自选策略或已有路由模拟出站请求，复用真实的脱敏流程。
    # 返回各层命中、改写结果和转发文本，成功时保存短期映射供模拟回填。
    def send(self, gateway, identity, body):
        if not isinstance(body, dict) or "text" not in body:
            raise invalid("Supply test text and a preview policy.")
        text = self._text(body["text"])
        profile = gateway.profiles.get(identity["profile_id"], active=True)
        if body.keys() == {"text", "level", "mode", "semantic_refs"}:
            level, mode = body["level"], body["mode"]
            policies = profile.semantic_library.resolve(body["semantic_refs"])
            if (type(level) is not int or level not in (1, 2, 3) or mode not in ("redact", "block")
                    or (level == 3) != bool(policies)):
                raise invalid("Use levels 1–3 and select semantic rules or groups for level 3.")
            route = Route("http://127.0.0.1", "local-preview", gate2=level >= 2,
                          on_sensitive=mode, gate3_policies=policies)
        elif body.keys() == {"model", "text"} and body["model"] is None:
            route = Route("http://127.0.0.1", "local-preview", gate2=False)
        elif body.keys() == {"model", "text"} and isinstance(body["model"], str):
            route = profile.route(profile.resolve_alias(body["model"]))
        else:
            raise invalid("Supply test text and a valid preview policy.")
        if uses_local_detector(route, profile.detector_models) and (len(text) > MAX_FIELD_CHARS or model_pressure()):
            raise GatewayError(503, "detector_unavailable", "Preview exceeds the detector resource budget.")
        gateway = selected_gateway(gateway, profile)
        if gateway.detectors:
            gateway.detectors.ensure(route)
        trace = Trace()
        rewrite = {}
        context = PrivacyContext(gateway.privacy, route, trace=trace, rewrite_diagnostics=rewrite)
        action = "completed"
        steps = []
        # 检测器和模型客户端共用本次预览的步骤列表，结束后恢复原上下文。
        detector_token = detector_steps.set(steps)
        model_token = completion_observer.set(steps)
        try:
            sent = gateway.chat.request({"model": "local-preview", "messages": [
                {"role": "user", "content": text},
            ]}, context)["messages"][-1]["content"]
        except GatewayError as error:
            if error.status not in (422, 503):
                raise
            action = error.code
            sent = None
        finally:
            completion_observer.reset(model_token)
            detector_steps.reset(detector_token)
        result = {"forwarded": sent, "action": action, "hits": dict(context.counts), "findings": trace.findings,
                  "omitted_findings": trace.omitted_findings, "preview_id": None, "rewrite": rewrite or None,
                  "steps": steps}
        context.rewrite_diagnostics = None
        # 每次预览都清除上一次的映射，只有成功时才保存新的回填上下文。
        key = identity["id"]
        self.clear(key)
        if sent is not None:
            preview_id = uuid4().hex
            context.trace = None
            with self._lock:
                self._prune()
                self._contexts.pop(key, None)
                self._contexts[key] = (monotonic() + 600, preview_id, context)
                while len(self._contexts) > 32:
                    self._contexts.popitem(last=False)
            result["preview_id"] = preview_id
        return result

    # 使用预览上下文还原模拟回复中的占位符。
    def receive(self, gateway, identity, body):
        if not isinstance(body, dict) or body.keys() != {"preview_id", "text"}:
            raise invalid("Supply a preview ID and reply text.")
        text = self._text(body["text"])
        with self._lock:
            self._prune()
            record = self._contexts.get(identity["id"])
            if record is None or body["preview_id"] != record[1]:
                raise GatewayError(404, "preview_not_found", "This preview has expired. Run the outgoing test again.")
            context = record[2]
        response = {"choices": [{"message": {"role": "assistant", "content": text}}]}
        received = gateway.chat.response(response, "local-preview", context)
        return {"returned": received["choices"][0]["message"]["content"]}
