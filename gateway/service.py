"""Keep profile state attached to a completion from ingress through audit."""

from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
import re
from threading import Lock
from time import monotonic, time
from uuid import uuid4

from .chat import ChatCompletions
from .continuity import Continuity
from .debug import DebugTraces, Trace
from .errors import GatewayError, invalid
from .privacy import PrivacyContext, PrivacyEngine
from .profiles import Profile, ProfileStore
from .review import RequestReviews
from .storage.mappings import SessionMappings

SESSION_ID = re.compile(r"[0-9a-f]{32}")


class GatewayService:
    def __init__(self, profiles: ProfileStore, privacy: PrivacyEngine, upstream, accounts=None, detectors=None):
        self.profiles = profiles
        self.privacy = privacy
        self.upstream = upstream
        self.accounts = accounts
        self.detectors = detectors
        self.chat = ChatCompletions()
        self.continuity = Continuity()
        self.mappings = SessionMappings()
        self.debug = DebugTraces()
        self.reviews = RequestReviews()
        # Different sessions usually proceed in parallel. Updates for one session stay ordered.
        self._session_locks = tuple(Lock() for _ in range(64))

    def create_session(self, profile_id, body):
        if not isinstance(body, dict) or body.keys() != {"model"} or not isinstance(body["model"], str):
            raise invalid("A model alias is required.")
        profile = self.profiles.get(profile_id, active=True)
        alias = profile.resolve_alias(body["model"])
        return self.profiles.db(profile.id).create_session(alias, profile.route_version(alias))

    def session_mappings(self, profile_id, session_id, limit, offset):
        profile = self.profiles.get(profile_id)
        db = self.profiles.db(profile.id)
        db.check_session(session_id)
        return self.mappings.summaries(profile, db, session_id, limit, offset)

    def complete(self, body: dict, request_id: str | None = None, *,
                 profile_id: str | None = None, session_id: str | None = None, disconnected=None, notices=None):
        request_id = request_id or uuid4().hex
        profile = self.profiles.get(profile_id, active=True)
        if session_id is not None and not SESSION_ID.fullmatch(session_id):
            raise invalid("Invalid PrivacyGate session ID.")
        lock = (self._session_locks[hash((profile.id, session_id)) % len(self._session_locks)]
                if session_id else nullcontext())
        with lock:
            return self._complete(profile, body, request_id, session_id, disconnected, notices)

    def _complete(self, profile: Profile, body, request_id, session_id, disconnected=None, notices=None):
        started = monotonic()
        db = self.profiles.db(profile.id)
        alias = None
        context = None
        action = "internal_error"
        mode = None
        capture = self.debug.begin(profile.id)
        trace = Trace() if capture is not None else None
        try:
            if trace:
                trace.put("received", body)
            self.chat.validate(body)
            requested_alias = body["model"]
            alias = profile.resolve_alias(requested_alias)
            route = profile.route(alias)
            continuous = profile.gate3_failure == "continue" and route.on_sensitive == "redact"
            fallback = None
            semantic = bool(route.gate3_policies)
            manual = semantic and profile.gate3_failure == "manual"
            review_trace = (trace or Trace()) if manual else trace
            if self.accounts is not None and route.api_key_env is not None:
                raise GatewayError(503, "upstream_key_unavailable", "Set this route's key in the account manager.")
            key = self.accounts.upstream_key(profile.id, route) if self.accounts is not None else None
            if not continuous and self.detectors is not None:
                self.detectors.ensure_gate2(route)
            if session_id is not None:
                db.use_session(session_id, alias, profile.route_version(alias))
            mode, mapping = self.mappings.open(profile, db, session_id if route.restore_pii else None)
            diagnostics = {} if manual else None

            def prepare(selected):
                return PrivacyContext(self.privacy, selected, mapping.values() if mapping else None,
                                      mapping.types() if mapping else None, trace=review_trace,
                                      rewrite_diagnostics=diagnostics)

            ignored_gate3 = False
            if continuous:
                forwarded, context, fallback = self.continuity.request(self, body, route, mapping, trace, disconnected)
                trace = context.trace
            else:
                context = prepare(route)
            if semantic and not continuous:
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
                        review_trace.put("review_source", body)
                        decision = self.reviews.wait(profile.id, request_id, {
                            "route": alias, "issue": error.code,
                            "source": review_trace.stages.pop("review_source"),
                            "reason": diagnostics.get("result") if error.code == "invalid_rewrite" else None,
                            "findings": [hit for hit in review_trace.findings if hit["gate"] == "gate3"],
                        }, disconnected)
                        if decision == "edit":
                            raise GatewayError(422, "review_edit_requested",
                                               "Edit the blocked message in your harness and resend.") from None
                    ignored_gate3 = True
                    gate3_hits = context.counts["gate3"]
                    if review_trace:
                        review_trace.tokens.clear()
                    context = prepare(replace(route, gate3_policies=(), semantic_refs=()))
                    context.counts["gate3"] = gate3_hits
                    forwarded = self.chat.request(body, context)
            elif not continuous:
                forwarded = self.chat.request(body, context)
            if mapping is not None:
                mapping.save(context.restore_values, context.entity_types)
            if trace:
                trace.put("forwarded", forwarded)
            if disconnected is not None and disconnected.is_set():
                raise GatewayError(408, "review_expired", "The harness disconnected before forwarding.")
            upstream_options = {"managed_key": key}
            if trace:
                upstream_options["observe"] = lambda response: trace.put("upstream_reply", response)
            response = self.upstream.complete(route, forwarded, **upstream_options)
            if continuous:
                result, context, inbound = self.continuity.response(self.chat, response, requested_alias, context)
                trace = context.trace
                if trace and inbound:
                    trace.put("response_fallback", inbound)
                if notices is not None:
                    notices.extend(item for item in (fallback, inbound) if item)
                fallback = fallback or inbound
            else:
                result = self.chat.response(response, requested_alias, context)
            if trace:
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
            if trace:
                if context:
                    trace.put("mappings", [
                        {"placeholder": token, "original": context.restore_values.get(token),
                         "entity_type": entity, "restorable": token in context.restore_values}
                        for token, entity in trace.tokens.items()
                    ])
                self.debug.save(profile.id, request_id, capture, trace, action=action, hits=hits,
                                mapping_mode=mode, session_id=session_id)
            db.add_event({
                "request_id": request_id, "created_at": int(time()), "model": alias, "action": action,
                "hits": hits, "elapsed_ms": round((monotonic() - started) * 1000),
                "config_version": profile.config_version,
            }, profile.audit_retention_days)
