"""Native Chat Completions transport for server-configured upstreams."""

import json

import httpx

from .config import Route, secret
from .errors import GatewayError, upstream_error

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class ChatUpstream:
    # 保存用于访问上游模型的 HTTP 客户端。
    def __init__(self, client: httpx.Client):
        self.client = client

    # 根据路由和凭据请求上游 Chat Completions，返回模型回复。
    def complete(self, route: Route, body: dict, *, managed_key: str | None = None, observe=None, stream=None) -> dict:
        try:
            key = managed_key if route.credential_id else secret(route.api_key_env)
        except ValueError:
            raise GatewayError(503, "upstream_key_unavailable", "The model route's credential is unavailable.") from None
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        url = route.base_url.rstrip("/") + "/chat/completions"
        try:
            with self.client.stream("POST", url, json=body, headers=headers, timeout=route.timeout) as response:
                if observe and not response.is_success:
                    # Buffer at most one small body excerpt for debugging failed upstream requests.
                    try:
                        chunk = next(response.iter_bytes(chunk_size=4096), b"")
                    except httpx.HTTPError:
                        chunk = b""
                    observe({"http_status": response.status_code,
                             "body_excerpt": chunk.decode("utf-8", errors="replace")})
                response.raise_for_status()
                if stream:
                    parsed = stream.collect(response, MAX_RESPONSE_BYTES)
                    if observe:
                        observe(parsed)
                    return parsed
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE_BYTES:
                        if observe:
                            observe({"http_status": response.status_code, "body_excerpt":
                                     data[:4096].decode("utf-8", errors="replace"), "truncated": True})
                        raise upstream_error()
            try:
                parsed = json.loads(data)
                # 提前验证回复能按严格 JSON 和 UTF-8 返回给客户端。
                json.dumps(parsed, allow_nan=False, ensure_ascii=False).encode("utf-8")
            except (ValueError, RecursionError):
                if observe:
                    observe({"http_status": response.status_code, "body_excerpt":
                             data[:4096].decode("utf-8", errors="replace"), "truncated": len(data) > 4096})
                raise
        except httpx.TimeoutException:
            raise GatewayError(504, "upstream_timeout", "The configured model timed out.") from None
        except (httpx.HTTPError, ValueError, RecursionError):
            raise upstream_error() from None
        if observe:
            observe(parsed)
        if not isinstance(parsed, dict):
            raise upstream_error()
        return parsed
