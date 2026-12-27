"""Shared JSON request parsing and protocol error responses."""

import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .errors import GatewayError, invalid

MAX_REQUEST_BYTES = 1024 * 1024


# 拒绝 JSON 中的非标准数值常量。
def reject_constant(_):
    raise ValueError("Nonfinite JSON number")


# 将键值对转换成字典并拒绝重复键。
def unique_object(pairs):
    value = {}
    for key, item in pairs:
        # 同名字段可能被不同解析器取首值或末值，直接拒绝有歧义的请求。
        if key in value:
            raise ValueError("Duplicate object key")
        value[key] = item
    return value


# 读取并验证 HTTP 请求中的 JSON 数据。
async def read_json(request: Request, limit: int = MAX_REQUEST_BYTES):
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type != "application/json":
        raise GatewayError(415, "unsupported_media_type", "Use application/json for this endpoint.")
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise GatewayError(413, "request_too_large", "The request body exceeds the configured limit.")
    try:
        result = json.loads(data, parse_constant=reject_constant, object_pairs_hook=unique_object)
        # Reject invalid Unicode and numeric overflow before forwarding or returning JSON.
        json.dumps(result, allow_nan=False, ensure_ascii=False).encode("utf-8")
        return result
    except (ValueError, RecursionError):
        raise invalid("The request must contain a valid JSON body.") from None


# 注册统一的协议错误响应处理器。
def install_errors(app: FastAPI):
    # 将网关异常转换成携带请求 ID 的 JSON 响应。
    @app.exception_handler(GatewayError)
    async def gateway_error(request: Request, error: GatewayError):
        request_id = getattr(request.state, "request_id", None)
        headers = {"X-Request-ID": request_id} if request_id else {}
        return JSONResponse(status_code=error.status, headers=headers, content={
            "error": {"message": str(error), "type": error.code, "code": error.code},
        })
