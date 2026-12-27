"""Non-streaming OpenAI-compatible Chat Completions transport."""

import json
import math
from contextvars import ContextVar
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


completion_observer = ContextVar("gate3_completion_observer", default=None)


class ChatCompletionError(RuntimeError):
    """The endpoint did not return a complete text response."""


class _NoRedirect(HTTPRedirectHandler):
    # 禁止重定向，避免隐私文本被转发到其他地址。
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAIChatClient:
    # 初始化兼容 OpenAI 协议的模型服务连接配置。
    def __init__(
        self, *, base_url: str, model: str, api_key: str | None = None,
        timeout: float = 120, temperature: float = 0.0,
    ):
        url = urlsplit(base_url)
        if (
            url.scheme not in {"http", "https"} or not url.hostname
            or url.username is not None or url.query or url.fragment
        ):
            raise ValueError("base_url must be an HTTP(S) API root such as http://127.0.0.1:8080/v1")
        if not model.strip():
            raise ValueError("model must not be blank")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        if not 0 <= temperature <= 2:
            raise ValueError("temperature must be between 0 and 2")
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._timeout = timeout
        self._temperature = temperature
        self._headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        # Keep the policy and source text on the configured connection.
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    # 发送非流式聊天请求，返回模型生成的文本。
    def complete(self, *, system: str, user: str, max_tokens: int) -> str:
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self._temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        request = Request(self._endpoint, json.dumps(body, ensure_ascii=False).encode("utf-8"), self._headers)
        step = observe_request(body)
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                payload = json.load(response)
        except HTTPError as error:
            error.close()
            if step is not None:
                step["error"] = f"HTTP {error.code}"
            raise ChatCompletionError(f"Chat Completions returned HTTP {error.code}") from None
        except (OSError, HTTPException) as error:
            if step is not None:
                step["error"] = type(error).__name__
            raise ChatCompletionError(f"Chat Completions request failed ({type(error).__name__})") from None
        except (ValueError, RecursionError):
            if step is not None:
                step["error"] = "invalid_response_json"
            raise ChatCompletionError("Chat Completions returned invalid JSON") from None

        return response_text(payload, step)


def observe_request(body):
    """Record the same L3 preview fields across transports, excluding provider options."""
    observer = completion_observer.get()
    if observer is None:
        return None
    fields = json.loads(body["messages"][1]["content"])
    step = {"stage": "gate3_analysis" if "policies" in fields else "gate3_rewrite",
            "request": {key: body[key] for key in ("model", "messages", "max_tokens", "stream")}}
    observer.append(step)
    return step


def response_text(payload, step):
    """Only the final content and finish reason belong in a detector trace."""
    try:
        choice = payload["choices"][0]
        finish_reason = choice["finish_reason"]
        message = choice["message"]
        content = message["content"]
    except (KeyError, IndexError, TypeError):
        if step is not None:
            step["error"] = "invalid_response_shape"
        raise ChatCompletionError("Chat Completions returned an invalid response") from None
    if step is not None:
        step["output"] = content
        step["finish_reason"] = finish_reason
    # 达到长度上限时，即使已有正文也可能缺少后半段隐私线索。
    if finish_reason == "length":
        raise ChatCompletionError("Chat Completions reached the output or context token limit")
    if finish_reason != "stop" or message.get("refusal") or message.get("tool_calls"):
        raise ChatCompletionError("Chat Completions did not finish with a text response")
    if not isinstance(content, str) or not content.strip():
        raise ChatCompletionError("Chat Completions returned empty or non-text content")
    return content
