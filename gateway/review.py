"""Short-lived decisions for model requests waiting on their account owner."""

from math import ceil
from threading import Event, Lock
from time import monotonic

from .errors import GatewayError, invalid


class RequestReviews:
    # 初始化待确认请求列表和访问锁。
    def __init__(self):
        self._pending = {}
        self._lock = Lock()

    # 登记待人工确认的请求并等待账号所有者的决定。
    def wait(self, profile, request_id, details, disconnected=None):
        key = (profile, request_id)
        ready = Event()
        item = {"details": {"request_id": request_id, **details}, "ready": ready, "decision": None,
                "deadline": monotonic() + 60, "disconnected": disconnected}
        with self._lock:
            if len(self._pending) >= 8:
                raise GatewayError(503, "review_busy", "Too many requests are awaiting local review.")
            self._pending[key] = item
        try:
            while not ready.wait(.25):
                if self._expired(item):
                    break
            # 确认与断开连接可能同时发生，唤醒后再次检查请求是否有效。
            if self._expired(item):
                raise GatewayError(408, "review_expired", "Local review expired without sending the request.")
            return item["decision"]
        finally:
            with self._lock:
                del self._pending[key]

    # 查询指定账号当前待确认的请求。
    def pending(self, profile):
        with self._lock:
            return [dict(item["details"], remaining_seconds=ceil(item["deadline"] - monotonic()))
                    for (owner, _), item in self._pending.items()
                    if owner == profile and item["decision"] is None and not self._expired(item)]

    # 判断待确认请求是否已过期。
    @staticmethod
    def _expired(item):
        disconnected = item["disconnected"]
        return monotonic() >= item["deadline"] or (disconnected is not None and disconnected.is_set())

    # 提交账号所有者对指定待确认请求的处理决定。
    def resolve(self, profile, request_id, body):
        if not isinstance(body, dict) or body.keys() != {"decision"} or body["decision"] not in (
            "ignore_gate3", "edit"
        ):
            raise invalid("Select a valid local review decision.")
        with self._lock:
            item = self._pending.get((profile, request_id))
            if item is None or item["decision"] is not None or self._expired(item):
                raise GatewayError(404, "review_not_found", "The request is no longer awaiting review.")
            item["decision"] = body["decision"]
            item["ready"].set()
        return {"accepted": True}
