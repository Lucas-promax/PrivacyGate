"""Keep profile state attached to a completion from ingress through audit."""

from copy import deepcopy
from dataclasses import replace
import re
from time import monotonic, time
from uuid import uuid4

from .adaptive import Adaptive, DetectionCache
from .chat import ChatCompletions
from .continuity import Continuity
from .debug import DebugTraces, Trace
from .demo_models import selected_gateway
from .errors import GatewayError, invalid
from .memory import history_over_budget, model_pressure, uses_local_detector
from .privacy import PrivacyContext, PrivacyEngine
from .profiles import Profile, ProfileStore
from .review import RequestReviews
from .runtime import Runtime
from .streaming import Stream
from .storage.history import History
from .storage.mappings import SessionMappings

SESSION_ID = re.compile(r"[0-9a-f]{32}")


class GatewayService:
    # 组装网关服务，集中管理检测器、会话映射、人工确认和任务调度。
    def __init__(self, profiles: ProfileStore, privacy: PrivacyEngine, upstream, accounts=None, detectors=None):
        self.profiles = profiles
        self.privacy = privacy
        self.upstream = upstream
        self.accounts = accounts
        self.detectors = detectors
        self.chat = ChatCompletions()
        self.continuity = Continuity()
        self.detection_cache = DetectionCache()
        self.mappings = SessionMappings()
        self.debug = DebugTraces()
        self.reviews = RequestReviews()
        self.runtime = Runtime(profiles.root)

    # 根据账号和模型别名创建会话，返回会话记录。
    def create_session(self, profile_id, body):
        if not isinstance(body, dict) or body.keys() != {"model"} or not isinstance(body["model"], str):
            raise invalid("A model alias is required.")
        profile = self.profiles.get(profile_id, active=True)
        alias = profile.resolve_alias(body["model"])
        return self.profiles.db(profile.id).create_session(alias, profile.route_version(alias))

    # 分页查询指定账号会话的占位符映射摘要。
    def session_mappings(self, profile_id, session_id, limit, offset):
        profile = self.profiles.get(profile_id)
        db = self.profiles.db(profile.id)
        db.check_session(session_id)
        return self.mappings.summaries(profile, db, session_id, limit, offset)

    # 校验账号和会话 ID，为本次请求选择检测器并登记任务。
    # 返回模型回复和实际使用的映射模式，供接口设置响应头。
    def complete(self, body: dict, request_id: str | None = None, *,
                 profile_id: str | None = None, session_id: str | None = None, disconnected=None, notices=None,
                 emit=None, client="Harness", file_edits=False):
        request_id = request_id or uuid4().hex
        profile = self.profiles.get(profile_id, active=True)
        if session_id is not None and not SESSION_ID.fullmatch(session_id):
            raise invalid("Invalid PrivacyGate session ID.")
        with self.runtime.job(profile.id, request_id, client, session_id, disconnected, admit=False) as job:
            selected = selected_gateway(self, profile)
            return selected._complete(profile, body, request_id, session_id, job, notices, emit, file_edits)

    # 按账号路由检测并脱敏，失败时按策略阻断、等待确认或降低检测等级。
    # 转发后校验工具参数、还原回复正文，无论成功或失败都记录耗时和命中情况。
    def _complete(self, profile: Profile, body, request_id, session_id, job, notices, emit, file_edits):
        disconnected = job
        history = History(self.accounts, profile.id) if self.accounts else None
        saving = history.options()["mode"] if history else "off"
        fallback = None
        stream = None
        if notices is None:
            notices = []
        started = job.start
        db = self.profiles.db(profile.id)
        alias = None
        context = None
        action = "internal_error"
        mode = None
        capture = self.debug.begin(profile.id)
        trace = Trace()
        archive = {}
        try:
            job.enter("detect")
            if saving == "full":
                archive["received"] = deepcopy(body)
            trace.put("received", body)
            self.chat.validate(body)
            requested_alias = body["model"]
            alias = profile.resolve_alias(requested_alias)
            route = profile.route(alias)
            job.meta.update(model=alias, stream=bool(emit), policy=route.on_sensitive)
            continuous = profile.gate3_failure == "continue" and route.on_sensitive == "redact"
            adaptive = profile.gate3_failure == "adaptive" and route.on_sensitive == "redact" and route.gate2
            limited = False
            # 自适应模式逐字段分配预算，其余模式先按整段历史评估资源需求。
            if route.gate2 and not adaptive:
                local = uses_local_detector(route, profile.detector_models)
                reason = ("history_size" if history_over_budget(body["messages"], local=local) else
                          "memory_pressure" if local and model_pressure() else None)
                if reason:
                    job.pool.log(job.owner, "detector", reason, job.key, "WARN")
                    # 阻断策略需要完整检测。资源不足时直接拒绝请求。
                    if route.on_sensitive == "block":
                        raise GatewayError(503, "detector_unavailable", "Detection exceeds the resource budget.")
                    route = replace(route, gate2=False, gate3_policies=(), semantic_refs=())
                    limited = True
            semantic = bool(route.gate3_policies)
            manual = semantic and profile.gate3_failure == "manual"
            if self.accounts is not None and route.api_key_env is not None:
                raise GatewayError(503, "upstream_key_unavailable", "Set this route's key in the account manager.")
            key = self.accounts.upstream_key(profile.id, route) if self.accounts is not None else None
            if route.gate2 and not (continuous or adaptive) and self.detectors is not None:
                self.detectors.ensure_gate2(route)
            if session_id is not None:
                db.use_session(session_id, alias, profile.route_version(alias))
            mode, mapping = self.mappings.open(profile, db, session_id if route.restore_pii else None)
            diagnostics = {} if manual else None

            # 每次尝试都从同一份会话映射开始，避免沿用失败尝试生成的占位符。
            def prepare(selected):
                return PrivacyContext(self.privacy, selected, mapping.values() if mapping else None,
                                      mapping.types() if mapping else None, trace=trace,
                                      rewrite_diagnostics=diagnostics, file_edits=file_edits)

            ignored_gate3 = False
            if adaptive:
                policy = Adaptive(self, job, route, (profile.route_version(alias), profile.config_version),
                                  profile.detector_models)
                context = prepare(policy.rules)
                forwarded = self.chat.request(deepcopy(body), context, adaptive=policy)
                trace = context.trace
                fallback = policy.status()
            elif continuous:
                forwarded, context, fallback = self.continuity.request(
                    self, body, route, mapping, trace, disconnected, file_edits=file_edits)
                trace = context.trace
            else:
                context = prepare(route)
            if semantic and not (continuous or adaptive):
                try:
                    if self.detectors is not None:
                        try:
                            self.detectors.ensure_gate3(route)
                        except GatewayError as error:
                            if error.code != "detector_unavailable":
                                raise
                            raise GatewayError(error.status, "gate3_unavailable", str(error)) from None
                    forwarded = self.chat.request(deepcopy(body), context)
                except GatewayError as error:
                    if self.accounts is None or error.code not in {
                        "gate3_unavailable", "gate3_error", "invalid_analysis", "invalid_rewrite"
                    }:
                        raise
                    if manual:
                        trace.put("review_source", body)
                        job.enter("review")
                        decision = self.reviews.wait(profile.id, request_id, {
                            "route": alias, "issue": error.code, "client": job.meta["client"],
                            "source": trace.stages.pop("review_source"),
                            "reason": diagnostics.get("result") if error.code == "invalid_rewrite" else None,
                            "findings": [hit for hit in trace.findings if hit["gate"] == "gate3"],
                        }, disconnected)
                        if decision == "edit":
                            raise GatewayError(422, "review_edit_requested",
                                               "Edit the blocked message in your harness and resend.") from None
                    if manual:
                        job.enter("detect")
                    # 保留 Gate 3 命中数，清空替换记录，从原文重新执行 Gate 1 和 Gate 2。
                    ignored_gate3 = True
                    gate3_hits = context.counts["gate3"]
                    trace.tokens.clear()
                    trace.reset_changes()
                    context = prepare(replace(route, gate3_policies=(), semantic_refs=()))
                    context.counts["gate3"] = gate3_hits
                    forwarded = self.chat.request(body, context)
            elif not (continuous or adaptive):
                forwarded = self.chat.request(body, context)
            if limited and not fallback:
                fallback = "l1"
            # 发送前保存映射，后续轮次才能识别本次发给模型的占位符。
            if mapping is not None:
                mapping.save(context.restore_values, context.entity_types)
            if saving in ("masked", "full"):
                archive["forwarded"] = forwarded
            trace.put("forwarded", forwarded)
            job.check()
            job.meta["hits"] = dict(context.counts)
            job.enter("upstream")
            if ignored_gate3:
                notices.append("l2")
            elif fallback:
                notices.append(fallback)
            upstream_options = {"managed_key": key}
            upstream_options["observe"] = lambda response: trace.put("upstream_reply", response)
            if emit:
                stream = Stream(emit, job, requested_alias, context,
                                forwarded.get("stream_options", {}).get("include_usage", False))
                upstream_options["stream"] = stream
            response = self.upstream.complete(route, forwarded, **upstream_options)
            if saving in ("masked", "full"):
                archive["upstream_reply"] = deepcopy(response)
            job.check()
            usage = response.get("usage")
            if isinstance(usage, dict):
                job.meta["usage"] = {k: v for k, v in usage.items() if type(v) is int and k in
                                     ("prompt_tokens", "completion_tokens", "total_tokens")}
            # 从首个片段到回复结束计算生成速率，扣除首个 token。
            if "ttft" in job.meta and job.meta.get("usage", {}).get("completion_tokens"):
                duration = monotonic() - job.since - job.meta["ttft"]/1000
                if duration > .001:
                    job.meta["tps"] = round((usage["completion_tokens"] - 1) / duration, 1)
            choices = response.get("choices")
            if isinstance(choices, list) and any(
                    isinstance(c, dict) and isinstance(c.get("message"), dict) and c["message"].get("tool_calls")
                    for c in choices):
                job.enter("detect")
            else:
                job.enter("restore")
            if continuous:
                result, context, inbound = self.continuity.response(self.chat, response, requested_alias, context)
                trace = context.trace
                if inbound:
                    trace.put("response_fallback", inbound)
                    notices.append(inbound)
                fallback = fallback or inbound
            else:
                result = self.chat.response(response, requested_alias, context)
            if saving == "full":
                archive["returned"] = result
            if stream:
                stream.finish(result, notices)
            trace.put("returned", result)
            action = "completed_gate3_ignored" if ignored_gate3 else "completed"
            if fallback:
                action = f"completed_fallback_{fallback}"
            return result, mode
        except GatewayError as error:
            action = error.code
            raise
        finally:
            hits = dict(context.counts) if context else {}
            if context:
                trace.put("mappings", [
                    {"placeholder": token, "original": context.restore_values.get(token),
                     "entity_type": entity, "restorable": token in context.restore_values}
                    for token, entity in trace.tokens.items()
                ])
            # 未生成转发内容时，清除中途的替换记录，避免展示未生效的改动。
            if "forwarded" not in trace.stages:
                trace.reset_changes()
            self.debug.save(profile.id, request_id, capture, trace, action=action, hits=hits,
                            mapping_mode=mode, session_id=session_id)
            job.leave()
            job.action = action
            job.meta["hits"] = hits
            if context:
                job.meta["entities"] = dict(context.entities)
            for name, ms in job.gates.copy().items():
                self.runtime.log(profile.id, name, f"{hits.get(name, 0)} hits / {ms:.1f} ms", request_id)
            if history and saving != "off":
                history.record(job, saving, trace, fallback, archive)
            db.add_event({
                "request_id": request_id, "created_at": int(time()), "model": alias, "action": action,
                "hits": hits, "elapsed_ms": round((monotonic() - started) * 1000),
                "config_version": profile.config_version,
            }, profile.audit_retention_days)
