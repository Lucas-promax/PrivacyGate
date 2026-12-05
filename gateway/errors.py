"""Errors safe to expose in a protocol response."""


class GatewayError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def invalid(message: str) -> GatewayError:
    return GatewayError(400, "invalid_request", message)


def upstream_error() -> GatewayError:
    return GatewayError(502, "upstream_error", "The configured model returned an unusable response.")
