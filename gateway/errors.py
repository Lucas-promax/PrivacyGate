"""Errors safe to expose in a protocol response."""


class GatewayError(Exception):
    # 保存 HTTP 状态码、错误码和客户端提示。
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


# 构造客户端请求参数错误。
def invalid(message: str) -> GatewayError:
    return GatewayError(400, "invalid_request", message)


# 构造上游模型调用错误。
def upstream_error() -> GatewayError:
    return GatewayError(502, "upstream_error", "The configured model returned an unusable response.")
