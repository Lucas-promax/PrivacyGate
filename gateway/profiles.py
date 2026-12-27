"""Local profile settings, directory layout and first-run migration."""

from base64 import b64decode, b64encode
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
import re
from struct import unpack_from
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock
from uuid import NAMESPACE_URL, uuid4, uuid5
from zipfile import ZIP_DEFLATED, ZipFile

from .config import Gate2Settings, Gate3Settings, Route, Settings, available_detectors
from .errors import GatewayError, invalid
from .semantic import SemanticLibrary
from .storage.sqlite import ProfileDB

PROFILE_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
EDITABLE = {
    "name", "enabled", "workspace", "routes", "audit_retention_days",
    "mapping_mode", "mapping_ttl_seconds", "mapping_key_env",
    "active_route", "semantic_library", "gate3_failure", "detector_models",
}


# 通过临时文件写入 JSON 并原子替换目标文件。
def atomic_json(path: Path, data: dict):
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(file.name)
    try:
        with file:
            json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


# 校验配置字符串并返回合法值。
def string(value, name: str, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise invalid(f"{name} must be a nonblank string.")
    return value.strip()


@dataclass(frozen=True)
class Profile:
    id: str
    config_version: int
    name: str
    routes: dict[str, Route]
    enabled: bool = True
    workspace: str | None = None
    audit_retention_days: int | None = None
    mapping_mode: str = "request"
    mapping_ttl_seconds: int = 86400
    mapping_key_env: str | None = None
    active_route: str | None = None
    semantic_library: SemanticLibrary = field(default_factory=SemanticLibrary)
    gate3_failure: str = "manual"
    detector_models: dict[str, str] = field(default_factory=dict)

    # 从原始配置构造并校验账号 Profile 对象。
    @classmethod
    def parse(cls, key: str, version: int, data: dict):
        if not isinstance(data, dict) or data.keys() - EDITABLE:
            raise invalid("Unrecognized profile settings.")
        name = string(data.get("name"), "name")
        workspace = string(data.get("workspace"), "workspace", optional=True)
        enabled = data.get("enabled", True)
        retention = data.get("audit_retention_days")
        ttl = data.get("mapping_ttl_seconds", 86400)
        mode = data.get("mapping_mode", "request")
        key_env = string(data.get("mapping_key_env"), "mapping_key_env", optional=True)
        gate3_failure = data.get("gate3_failure", "manual")
        if gate3_failure not in ("ignore", "manual", "continue", "adaptive"):
            raise invalid("Invalid privacy failure handling mode.")
        if type(enabled) is not bool:
            raise invalid("enabled must be true or false.")
        if retention is not None and (type(retention) is not int or not 1 <= retention <= 36500):
            raise invalid("audit_retention_days must be between 1 and 36500.")
        if type(ttl) is not int or not 1 <= ttl <= 31536000:
            raise invalid("mapping_ttl_seconds must be between 1 and 31536000.")
        if mode not in ("request", "session", "persistent") or (mode == "persistent" and key_env is None):
            raise invalid("Use request, session, or persistent mapping mode. Persistent mode requires a key reference.")
        source = data.get("routes", {})
        if not isinstance(source, dict):
            raise invalid("routes must be an object.")
        library = SemanticLibrary.parse(data["semantic_library"]) if "semantic_library" in data else SemanticLibrary()
        routes = {}
        for alias, config in source.items():
            if not ALIAS.fullmatch(alias) or not isinstance(config, dict):
                raise invalid("Invalid model route.")
            if "api_key_env" in config:
                string(config["api_key_env"], "api_key_env", optional=True)
            try:
                raw = Route(**{name: value for name, value in config.items() if name != "gate3_review"})
            except (ValueError, TypeError, AttributeError, OverflowError):
                raise invalid("Invalid model route configuration.") from None
            if raw.semantic_refs:
                if raw.gate3_policies:
                    raise invalid("Use a semantic selection or inline policies for each route.")
                library.resolve(raw.semantic_refs)
            routes[alias] = raw
        models = data.get("detector_models", {})
        available = available_detectors(routes)
        if (not isinstance(models, dict) or models.keys() - {"gate2", "gate3"}
                or any(not isinstance(m, str) or m not in available for m in models.values())):
            raise GatewayError(400, "invalid_detector_model", "Configure the selected detector route first.")
        active_route = data.get("active_route")
        if active_route is not None and (not isinstance(active_route, str) or active_route not in routes):
            raise invalid("The active model route is not configured.")
        return cls(key, version, name, routes, enabled, workspace, retention, mode, ttl, key_env,
                   active_route, library, gate3_failure, models)

    # 将客户端模型别名解析为实际路由别名。
    def resolve_alias(self, alias: str) -> str:
        if alias == "default":
            return self.active_route or ("default" if "default" in self.routes else next(iter(self.routes), alias))
        return alias

    # 根据别名构造有效路由配置。
    def route(self, alias: str) -> Route:
        if alias not in self.routes:
            raise GatewayError(404, "model_not_found", "The model alias is not configured.")
        route = self.routes[alias]
        if route.semantic_refs:
            return replace(route, gate3_policies=self.semantic_library.resolve(route.semantic_refs))
        return route

    # 返回路由的配置版本标识。
    def route_version(self, alias: str) -> str:
        # 会话版本包含展开后的语义规则和映射设置，相关配置变更后需新建会话。
        route = asdict(self.route(alias))
        if not route["semantic_refs"]:
            del route["semantic_refs"]
        config = json.dumps(
            [route, self.mapping_mode, self.mapping_key_env, self.mapping_ttl_seconds],
            sort_keys=True, ensure_ascii=False,
        )
        return hashlib.sha256(config.encode()).hexdigest()

    # 返回账号可展示的配置摘要。
    def info(self, *, details=False):
        data = asdict(self)
        data.pop("semantic_library")
        if not details:
            data.pop("routes")
            data.pop("mapping_key_env")
        data["base_path"] = f"/profiles/{self.id}/v1"
        return data


class ProfileStore:
    # 初始化账号配置目录和共享检测设置，首次启动时导入旧配置。
    def __init__(self, root: Path, legacy: Settings | None = None):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.profiles = self.root / "profiles"
        if self.profiles.is_symlink():
            raise ValueError("Profile directory must be local to the data root")
        self.profiles.mkdir(exist_ok=True, mode=0o700)
        self._lock = RLock()
        shared = self.root / "service.json"
        if not shared.exists():
            # A stable first-run ID allows restarting an interrupted initial import.
            key = str(uuid5(NAMESPACE_URL, self.root.as_uri()))
            initial = Profile.parse(key, 1, {
                "name": "默认用户",
                "routes": {alias: asdict(route) for alias, route in (legacy.routes if legacy else {}).items()},
            })
            if not (self.profiles / key).exists():
                self._create(initial)
            atomic_json(shared, {
                "default_profile": key,
                "gate2": asdict(legacy.gate2 if legacy else Gate2Settings()),
                "gate3": asdict(legacy.gate3 if legacy else Gate3Settings()),
            })
        service = json.loads(shared.read_text(encoding="utf-8"))
        self.default_id = self.get(service["default_profile"]).id
        self.gate2 = Gate2Settings(**service["gate2"])
        self.gate3 = Gate3Settings(**service["gate3"])
        for profile in self.list():
            self.db(profile.id).initialize()

    # 解析指定账号的本地数据目录。
    def _directory(self, key: str) -> Path:
        path = self.profiles / key
        if not PROFILE_ID.fullmatch(key) or path.is_symlink() or not path.is_dir():
            raise GatewayError(404, "profile_not_found", "No such profile.")
        return path

    # 读取并验证指定账号配置。
    def get(self, key: str | None = None, *, active=False) -> Profile:
        key = self.default_id if key is None else key
        path = self._directory(key) / "settings.json"
        if path.is_symlink():
            raise OSError("Invalid profile settings file")
        try:
            with self._lock:
                data = json.loads(path.read_text(encoding="utf-8"))
            version = data.pop("config_version")
            if type(version) is not int or version < 1 or data.pop("id") != key:
                raise ValueError
            profile = Profile.parse(key, version, data)
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
            raise GatewayError(503, "profile_corrupt", "用户配置文件损坏，请检查 settings.json 或从备份恢复。") from None
        if active and not profile.enabled:
            raise GatewayError(403, "profile_disabled", "This profile is disabled.")
        return profile

    # 列出本地账号配置。
    def list(self):
        profiles = [self.get(path.name) for path in self.profiles.iterdir()
                    if PROFILE_ID.fullmatch(path.name) and path.is_dir() and not path.is_symlink()]
        return sorted(profiles, key=lambda profile: (profile.name.casefold(), profile.id))

    # 获取指定账号的数据库对象。
    def db(self, key: str) -> ProfileDB:
        return ProfileDB(self._directory(key) / "privacy.sqlite3")

    # 获取账号头像信息。
    def avatar(self, key: str) -> dict:
        path = self._directory(key) / "avatar.json"
        if path.is_symlink():
            raise OSError("Invalid profile avatar file")
        try:
            with self._lock:
                return self.validate_avatar(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return {"image": None}
        except (ValueError, RecursionError, GatewayError):
            raise GatewayError(503, "avatar_corrupt", "头像文件损坏，请重新上传或恢复默认头像。") from None

    # 校验头像数据格式及大小。
    @staticmethod
    def validate_avatar(body) -> dict:
        if not isinstance(body, dict) or body.keys() != {"image"}:
            raise invalid("Supply an avatar image or null.")
        image = body["image"]
        if image is not None:
            try:
                if not isinstance(image, str) or len(image) > 4 * ((256 * 1024 + 2) // 3):
                    raise ValueError
                data = b64decode(image, validate=True)
                if (not 57 <= len(data) <= 256 * 1024
                        or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
                        or not all(1 <= side <= 256 for side in unpack_from(">II", data, 16))
                        or data[-12:] != b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
                    raise ValueError
            except ValueError:
                raise invalid("Use a PNG avatar of up to 256 by 256 pixels and 256 KiB.") from None
            image = b64encode(data).decode("ascii")
        return {"image": image}

    # 保存账号头像数据。
    def save_avatar(self, key: str, body) -> dict:
        result = self.validate_avatar(body)
        path = self._directory(key) / "avatar.json"
        with self._lock:
            atomic_json(path, result)
        return result

    # 初始化账号目录和配置文件。
    def _create(self, profile: Profile):
        with TemporaryDirectory(dir=self.profiles, prefix=".new-") as staging:
            source = Path(staging)
            atomic_json(source / "settings.json", asdict(profile))
            ProfileDB(source / "privacy.sqlite3").initialize()
            source.rename(self.profiles / profile.id)

    # 创建并保存新账号配置。
    def create(self, data: dict):
        profile = Profile.parse(str(uuid4()), 1, data)
        with self._lock:
            self._create(profile)
        return profile

    # 校验并原子更新账号配置。
    def update(self, key: str, data: dict):
        if not isinstance(data, dict) or not data or data.keys() - (EDITABLE | {"config_version"}):
            raise invalid("Supply recognized profile settings.")
        with self._lock:
            before = self.get(key)
            version = data.get("config_version", before.config_version)
            if type(version) is not int or version != before.config_version:
                raise GatewayError(409, "profile_changed", "The profile has changed. Refresh before saving.")
            # 局部更新先合并旧配置，再整体校验，避免字段之间的约束失效。
            source = {field: getattr(before, field) for field in EDITABLE}
            source["routes"] = {alias: asdict(route) for alias, route in before.routes.items()}
            source["semantic_library"] = before.semantic_library.items()
            source.update({name: value for name, value in data.items() if name in EDITABLE})
            after = Profile.parse(key, before.config_version + 1, source)
            atomic_json(self._directory(key) / "settings.json", asdict(after))
            return after

    # 生成指定账号的本地备份。
    def backup(self, key: str, folder: Path) -> Path:
        with self._lock:
            profile = self.get(key)
            database = folder / "privacy.sqlite3"
            self.db(key).backup(database)
            target = folder / f"privacygate-{key}.zip"
            with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
                archive.writestr("settings.json", json.dumps(asdict(profile), ensure_ascii=False, indent=2))
                archive.write(database, "privacy.sqlite3")
            return target
