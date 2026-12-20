"""Opt-in, bounded local detection. Only the caller can send to the upstream."""
from contextvars import copy_context
from .runtime import CURRENT
from concurrent.futures import Future
from copy import copy, deepcopy
from dataclasses import replace
from threading import BoundedSemaphore, Thread
from time import monotonic

from .errors import GatewayError
from .privacy import PrivacyContext

# Per-attempt wall time, including cold starts and all history fields.
BUDGET = {3: 80, 2: 30, 1: 3}
RECOVERABLE = {"detector_unavailable", "gate3_unavailable", "gate3_error", "invalid_analysis",
               "invalid_rewrite", "unsafe_content"}


class DetectionTimeout(Exception):
    pass


class BestEffortContext(PrivacyContext):
    deadline = None
    partial = False

    # 检查检测时间预算，超时则抛出异常。
    def check_deadline(self):
        if self.deadline and monotonic() >= self.deadline:
            raise DetectionTimeout()

    def _analyze(self, text, kind):
        # Structured tool output may contain many independent JSON strings.
        self.check_deadline()
        return super()._analyze(text, kind)

    # 在时间限制内执行字段处理，必要时标记部分脱敏状态。
    def transform(self, text, kind, *, outgoing, **kwargs):
        self.check_deadline()
        try:
            return super().transform(text, kind, outgoing=outgoing, **kwargs)
        except GatewayError as error:
            # A structural field cannot be masked without changing the protocol.
            # At L1 keep masking the other fields instead of losing the whole request.
            if not outgoing or self.route.gate2 or error.code != "unsafe_content":
                raise
            self.partial = True
            return text


class UnfilteredRequest(PrivacyContext):
    def transform(self, text, kind, *, outgoing, **kwargs):
        if outgoing:
            return text
        return super().transform(text, kind, outgoing=False, **kwargs)


class UnrestoredReply:
    """A validated text response can still be read if restoration failed."""
    def __init__(self, route):
        self.route = route

    def restore(self, text):
        return text

    def tool_arguments(self, name, raw, *, outgoing):
        raise GatewayError(422, "unsafe_content", "Tool arguments could not be verified.")


class Continuity:
    def __init__(self):
        # An unresponsive native call must not consume unlimited threads or starve L1.
        self.slots = {level: BoundedSemaphore(8) for level in BUDGET}

    # 在受限后台线程中执行检测操作，返回结果或抛出超时异常。
    def run(self, level, operation, seconds):
        slot = self.slots[level]
        if not slot.acquire(blocking=False):
            raise DetectionTimeout()
        result = Future()

        job = CURRENT.get() if level > 1 else None
        if job and job.stage != "detect":
            job = None
        release = job.reserve_worker() if job else None
        if job and not release:
            slot.release()
            raise DetectionTimeout()

        def work():
            try:
                value = operation()
            except Exception as error:
                if release:
                    release()
                result.set_exception(error)
            else:
                if release:
                    release()
                result.set_result(value)
            finally:
                slot.release()

        try:
            Thread(target=copy_context().run, args=(work,), daemon=True, name=f"privacy-L{level}").start()
        except RuntimeError:
            if release:
                release()
            slot.release()
            raise DetectionTimeout() from None
        return result.result(timeout=seconds)

    # 在允许连续服务的策略下逐级尝试检测，返回外发请求、上下文及降级状态。
    def request(self, gateway, body, route, mapping, trace, disconnected, *, file_edits=False):
        highest = 3 if route.gate3_policies else 2 if route.gate2 else 1
        values = mapping.values() if mapping else None
        types = mapping.types() if mapping else None
        failures = []
        for level in range(highest, -1, -1):
            if disconnected is not None and disconnected.is_set():
                raise GatewayError(408, "review_expired", "Client disconnected before forwarding.")
            selected = route if level == 3 else replace(route, gate2=level == 2, gate3_policies=(), semantic_refs=())
            cls = BestEffortContext if level else UnfilteredRequest
            context = cls(gateway.privacy, selected, values, types, trace=deepcopy(trace), file_edits=file_edits)

            def attempt(context=context):
                if context.route.gate2 and gateway.detectors:
                    gateway.detectors.ensure(context.route)
                return gateway.chat.request(deepcopy(body), context)

            if not level:
                # Still validate all message fields, tool schemas, options and model alias.
                forwarded = gateway.chat.request(deepcopy(body), context)
            else:
                context.deadline = monotonic() + BUDGET[level]
                try:
                    forwarded = self.run(level, attempt, BUDGET[level])
                except GatewayError as error:
                    if error.code not in RECOVERABLE:
                        raise
                    failures.append((level, error.code))
                    continue
                except (TimeoutError, DetectionTimeout):
                    failures.append((level, "timeout"))
                    continue
                except Exception:
                    failures.append((level, "detector_exception"))
                    continue
                context.deadline = None
                if context.partial:
                    failures.append((level, "unsafe_content"))
            if failures and context.trace:
                context.trace.put("fallback", failures)
            status = None
            if not level:
                status = "raw"
            elif context.partial:
                status = "partial"
            elif failures:
                status = f"l{level}"
            return forwarded, context, status

    # 尝试还原并校验上游回复，必要时返回降级结果。
    def response(self, chat, payload, alias, context):
        # Never retry the upstream or execute a tool with unverified arguments.
        for level in ([2, 1] if context.route.gate2 else [1]):
            candidate = copy(context)
            candidate.route = replace(context.route, gate2=level == 2)
            candidate.trace = deepcopy(context.trace)
            candidate.counts = context.counts.copy()
            candidate.entities = context.entities.copy()
            try:
                result = self.run(level, lambda ctx=candidate: chat.response(deepcopy(payload), alias, ctx),
                                  min(10, BUDGET[level]))
                return result, candidate, "response_l1" if context.route.gate2 and level == 1 else None
            except GatewayError as error:
                if error.code not in RECOVERABLE:
                    raise
                if error.code == "unsafe_content":
                    break
            except Exception:
                continue
        try:
            plain = chat.response(deepcopy(payload), alias, UnrestoredReply(context.route))
            return plain, context, "unrestored"
        except GatewayError as error:
            if error.code != "unsafe_content":
                raise
        message = {"role": "assistant", "content": "本次回复未通过隐私处理，未执行本次工具调用。请调整请求后继续。"}
        return ({"model": alias, "choices": [{"index": 0, "finish_reason": "stop", "message": message}]},
                context, "response_stopped")
