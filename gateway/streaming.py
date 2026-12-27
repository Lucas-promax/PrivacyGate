"""Single-choice SSE bridge. Only assistant prose may leave before final validation."""
import asyncio
from concurrent.futures import TimeoutError
import json
import re
from contextlib import suppress
from time import monotonic, time

from fastapi.responses import StreamingResponse

from .errors import GatewayError, upstream_error
from .http_json import reject_constant, unique_object

PENDING = re.compile(r"\[(?:P(?:G(?:_(?:[0-9a-f]{0,12}|[0-9a-f]{12}_[0-9]{0,16}))?)?)?$")


# 解析上游 SSE 数据流并逐个产生事件。
def events(response, limit, job):
    buffer = bytearray()
    total = 0
    for chunk in response.iter_bytes():
        job.check()
        total += len(chunk)
        if total > limit:
            raise upstream_error()
        buffer.extend(chunk)
        lines = buffer.split(b"\n")
        # 网络分块可能截断一行 JSON，保留尾部等下一块补齐。
        buffer = lines.pop()
        for line in lines:
            if not line.startswith(b"data:"):
                continue
            raw = line[5:].strip()
            if raw == b"[DONE]":
                return
            event = json.loads(raw, parse_constant=reject_constant, object_pairs_hook=unique_object)
            json.dumps(event, ensure_ascii=False, allow_nan=False).encode("utf8")
            yield event
    if buffer.strip() != b"data: [DONE]":
        raise upstream_error()


class Stream:
    # 初始化流式回复的公共字段和待拼接的正文尾部。
    def __init__(self, emit, job, alias, context, include_usage=False):
        self.include_usage = include_usage
        self.emit, self.job, self.context = emit, job, context
        self.base = dict(id="chatcmpl-" + job.key, model=alias, created=int(time()), object="chat.completion.chunk")
        self.tail = ""
        self.started = False

    # 发送处理后的流式数据到客户端。
    def send(self, delta, finish=None, **extra):
        self.job.check()
        if not self.started:
            delta = {"role": "assistant", **delta}
            self.started = True
        self.emit(dict(self.base, choices=[dict(index=0, delta=delta, finish_reason=finish)], **extra))

    # 接收上游数据片段并维护流式回复状态。
    def feed(self, content):
        raw = self.tail + content
        # 占位符可能跨多个片段，暂存疑似前缀，只还原并发送已完整的文本。
        pending = PENDING.search(raw)
        self.tail = raw[pending.start():] if pending else ""
        safe = raw[:pending.start()] if pending else raw
        if safe:
            value = self.context.restore(safe)
            self.job.partial.append(value)
            self.job.meta["characters"] = self.job.meta.get("characters", 0) + len(value)
            duration = monotonic() - self.job.since - self.job.meta["ttft"]/1000
            if duration > .1:
                self.job.meta["cps"] = round(self.job.meta["characters"]/duration, 1)
            self.send({"content": value})

    # 逐条解析上游 SSE 事件，实时发送可还原的正文。
    # 工具调用和其他字段先累积，收到结束原因后组装成完整回复供统一校验。
    def collect(self, response, limit):
        message = {"role": "assistant", "content": ""}
        calls = {}
        usage = None
        finish = None
        try:
            for event in events(response, limit, self.job):
                if event.get("usage"):
                    usage = event["usage"]
                if event["choices"] == []:
                    continue
                choice, = event["choices"]
                delta = choice["delta"]
                if (finish or choice.get("index", 0) != 0 or choice.get("logprobs") is not None
                        or delta.get("role", "assistant") != "assistant"
                        or delta.keys() - {"role", "content", "reasoning_content", "refusal", "tool_calls"}):
                    raise upstream_error()
                if any(delta.get(k) for k in ("content", "reasoning_content", "tool_calls")):
                    self.job.meta.setdefault("ttft", round((monotonic()-self.job.since)*1000))
                for key in ("content", "reasoning_content", "refusal"):
                    if delta.get(key):
                        message[key] = message.get(key, "") + delta[key]
                        if key == "content":
                            self.feed(delta[key])
                for call in delta.get("tool_calls") or []:
                    index = call["index"]
                    if type(index) is not int or not 0 <= index < 128 or call.get("type", "function") != "function":
                        raise upstream_error()
                    # 多个工具调用的参数可能交错到达，按索引拼接后统一校验。
                    item = calls.setdefault(index, dict(id="", type="function", function=dict(name="", arguments="")))
                    item["id"] += call.get("id") or ""
                    for field in ("name", "arguments"):
                        item["function"][field] += call.get("function", {}).get(field) or ""
                finish = choice.get("finish_reason")
            if finish not in ("stop", "length", "tool_calls", "content_filter") or (calls and finish != "tool_calls"):
                raise upstream_error()
            if calls:
                message["tool_calls"] = [calls[i] for i in range(len(calls))]
            return dict(choices=[dict(message=message, index=0, finish_reason=finish)], usage=usage)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise upstream_error() from None

    # 完成最终回复校验后的流式输出。
    def finish(self, result, notices):
        choice = result["choices"][0]
        message = choice["message"]
        delta = {k: v for k, v in message.items() if k not in ("role", "content", "tool_calls")}
        if message.get("tool_calls"):
            delta["tool_calls"] = [dict(c, index=i) for i, c in enumerate(message["tool_calls"])]
        sent = "".join(self.job.partial)
        text = message.get("content") or ""
        # 已发送的正文无法撤回，最终校验结果必须以它开头。
        if not text.startswith(sent):
            raise upstream_error()
        if text[len(sent):]:
            delta["content"] = text[len(sent):]
        if delta:
            self.send(delta)
        self.send({}, choice.get("finish_reason") or "stop", privacygate=notices)
        if self.include_usage and result.get("usage"):
            self.emit(dict(self.base, choices=[], usage=result["usage"]))


# 将网关请求处理过程转换为客户端可消费的 SSE 响应。
async def stream_response(request, run, stop, notices):
    # Bounded handoff keeps a slow consumer from accumulating unbounded output.
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=32)

    # 将工作线程生成的事件放入异步队列，队列满时等待客户端消费。
    def emit(value):
        if stop.is_set() or loop.is_closed():
            raise GatewayError(408, "cancelled", "Client disconnected.")
        future = asyncio.run_coroutine_threadsafe(queue.put(value), loop)
        while True:
            try:
                return future.result(.25)
            except TimeoutError:
                if stop.is_set():
                    future.cancel()
                    raise GatewayError(408, "cancelled", "Client disconnected.")

    # 执行网关请求，结束时向队列写入错误或结束标记。
    def produce():
        try:
            run(emit)
            end = None
        except GatewayError as exc:
            end = exc
        except Exception:
            end = upstream_error()
        if not stop.is_set():
            with suppress(GatewayError, RuntimeError):
                emit(end)

    loop.run_in_executor(request.app.state.workers, produce)
    while True:
        try:
            first = await asyncio.wait_for(queue.get(), .25)
            break
        except asyncio.TimeoutError:
            if await request.is_disconnected():
                stop.set()
                raise GatewayError(408, "cancelled", "Client disconnected.")
    # 首个事件前仍能返回 HTTP 错误，开始推流后只能通过 SSE 报错。
    if isinstance(first, GatewayError):
        raise first

    # 按 SSE 格式输出队列中的事件，连接关闭时通知后台任务停止。
    async def output():
        try:
            value = first
            while value is not None:
                if isinstance(value, GatewayError):
                    yield 'data: ' + json.dumps({"error": {"code": value.code, "message": str(value)}}) + '\n\n'
                    return
                yield "data: " + json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n\n"
                value = await queue.get()
            yield "data: [DONE]\n\n"
        finally:
            stop.set()

    headers = {"X-Request-ID": request.state.request_id, "Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    if notices:
        headers["X-PrivacyGate-Fallback"] = ",".join(notices)
    return StreamingResponse(output(), media_type="text/event-stream", headers=headers)
