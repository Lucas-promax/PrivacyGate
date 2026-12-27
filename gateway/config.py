"""Load server-owned routes and detector settings from JSON."""

from dataclasses import dataclass
import math
import os
from pathlib import Path
import json
from urllib.parse import urlsplit

from .semantic import ITEM_ID


# A route alias alone can be reassigned to an unrelated endpoint.
DEMO_PROVIDERS = {
    "deepseek-flash": ("https://api.deepseek.com", "https://api.deepseek.com/v1"),
    "gpt-6.2-sol": ("https://ckffai.com/v1",),
}


# 从路由配置中筛选可用的演示检测模型，返回模型名和路由别名的映射。
def available_detectors(routes):
    result = {}
    for alias, route in routes.items():
        if route.credential_id and route.base_url.rstrip("/") in DEMO_PROVIDERS.get(route.model, ()):
            result.setdefault(route.model, alias)
    return result


# 校验并规范化上游服务地址。
def endpoint(value: str, *, local: bool = False) -> str:
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
        or url.query or url.fragment or url.port == 0
        or (local and url.hostname not in {"127.0.0.1", "::1"})
        or (not local and url.scheme != "https" and url.hostname not in {"127.0.0.1", "::1"})
    ):
        raise ValueError("Invalid endpoint. Use HTTPS for remote upstreams and a loopback IP for local detectors.")
    return value.rstrip("/")


# 从指定环境变量读取密钥。
def secret(name: str | None) -> str | None:
    if name is None:
        return None
    value = os.environ.get(name, "")
    if not value.strip() or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise ValueError(f"Missing or invalid credential in {name}")
    return value


# 校验超时配置值。
def timeout_value(value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("Timeout must be finite and positive")
    return value


@dataclass(frozen=True)
class Route:
    base_url: str
    model: str
    api_key_env: str | None = None
    timeout: float = 60
    tool_calls: bool = True
    gate2: bool = True
    gate3_policies: tuple[str, ...] = ()
    restore_pii: bool = False
    credential_id: str | None = None
    on_sensitive: str = "redact"
    semantic_refs: tuple[str, ...] = ()

    # 校验路由地址、凭据和检测策略，统一旧版配置中的回填设置。
    def __post_init__(self):
        endpoint(self.base_url)
        timeout_value(self.timeout)
        if not self.model.strip():
            raise ValueError("An upstream model is required")
        if any(type(value) is not bool for value in (self.tool_calls, self.gate2, self.restore_pii)):
            raise ValueError("Route flags must be true or false")
        if self.on_sensitive not in ("redact", "block"):
            raise ValueError("Use redact or block.")
        # Old profiles include this flag. Recovery now follows the processing mode.
        object.__setattr__(self, "restore_pii", self.on_sensitive == "redact")
        if self.credential_id is not None and (not isinstance(self.credential_id, str)
                or len(self.credential_id) != 32 or any(char not in "0123456789abcdef" for char in self.credential_id)
                or self.api_key_env is not None):
            raise ValueError("Invalid managed upstream credential.")
        if not isinstance(self.gate3_policies, (list, tuple)) or any(
            not isinstance(policy, str) or not policy.strip() for policy in self.gate3_policies
        ):
            raise ValueError("Gate 3 policies must be an array of nonblank strings")
        if not isinstance(self.semantic_refs, (list, tuple)) or any(
            not isinstance(key, str) or not ITEM_ID.fullmatch(key) for key in self.semantic_refs
        ) or len(set(self.semantic_refs)) != len(self.semantic_refs):
            raise ValueError("Invalid semantic rule or group references")
        # 语义改写前需要实体检测提供的敏感区间，启用 Gate 3 时必须同时启用 Gate 2。
        if self.gate3_enabled and not self.gate2:
            raise ValueError("Gate 3 requires Gate 2")
        object.__setattr__(self, "gate3_policies", tuple(self.gate3_policies))
        object.__setattr__(self, "semantic_refs", tuple(self.semantic_refs))

    # 判断路由是否启用语义检测。
    @property
    def gate3_enabled(self):
        return bool(self.gate3_policies or self.semantic_refs)


@dataclass(frozen=True)
class Gate2Settings:
    url: str = "http://127.0.0.1:8788"
    timeout: float = 30

    # 校验本地实体服务地址和超时时间。
    def __post_init__(self):
        endpoint(self.url, local=True)
        timeout_value(self.timeout)


@dataclass(frozen=True)
class Gate3Settings:
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "qwen3-4b-instruct-2507"
    timeout: float = 60

    # 校验本地语义服务地址、模型名和超时时间。
    def __post_init__(self):
        endpoint(self.base_url, local=True)
        timeout_value(self.timeout)
        if not self.model.strip():
            raise ValueError("A Gate 3 model is required")


@dataclass(frozen=True)
class Settings:
    routes: dict[str, Route]
    gate2: Gate2Settings = Gate2Settings()
    gate3: Gate3Settings = Gate3Settings()


# 从 JSON 文件读取路由及检测器配置，返回 Settings 对象。
def load_settings(path: str | Path) -> Settings:
    with Path(path).open(encoding="utf-8") as source:
        data = json.load(source)
    unknown = data.keys() - {"routes", "gate2", "gate3"}
    if unknown or not data.get("routes"):
        raise ValueError("Configuration must contain routes and recognized settings")
    return Settings(
        routes={alias: Route(**config) for alias, config in data["routes"].items()},
        gate2=Gate2Settings(**data.get("gate2", {})),
        gate3=Gate3Settings(**data.get("gate3", {})),
    )
