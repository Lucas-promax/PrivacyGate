"""Non-streaming OpenAI-compatible Chat Completions transport."""

import json
import math
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class ChatCompletionError(RuntimeError):
    """The endpoint did not return a complete text response."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAIChatClient:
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
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                payload = json.load(response)
        except HTTPError as error:
            error.close()
            raise ChatCompletionError(f"Chat Completions returned HTTP {error.code}") from None
        except (OSError, HTTPException) as error:
            raise ChatCompletionError(f"Chat Completions request failed ({type(error).__name__})") from None
        except (ValueError, RecursionError):
            raise ChatCompletionError("Chat Completions returned invalid JSON") from None

        try:
            choice = payload["choices"][0]
            finish_reason = choice["finish_reason"]
            message = choice["message"]
            content = message["content"]
        except (KeyError, IndexError, TypeError):
            raise ChatCompletionError("Chat Completions returned an invalid response") from None
        if finish_reason == "length":
            raise ChatCompletionError("Chat Completions reached the output or context token limit")
        if finish_reason != "stop" or message.get("refusal") or message.get("tool_calls"):
            raise ChatCompletionError("Chat Completions did not finish with a text response")
        if not isinstance(content, str) or not content.strip():
            raise ChatCompletionError("Chat Completions returned empty or non-text content")
        return content
