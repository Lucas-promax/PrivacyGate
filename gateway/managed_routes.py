"""Editable per-account upstream routes and active-model selection."""

from dataclasses import asdict
from threading import Lock

from .config import Route, endpoint
from .errors import GatewayError, invalid
from .profiles import ALIAS
from .semantic import rule_ids


class ManagedRoutes:
    # 绑定账号存储并初始化路由更新锁。
    def __init__(self, accounts):
        self.accounts = accounts
        self.profiles = accounts.profiles
        self._lock = Lock()

    # 合并已有路由和表单修改，校验检测等级、规则引用和上游地址。
    # 新密钥先写入账号存储，配置更新失败时删除新密钥，成功后清理旧密钥。
    def update(self, profile_id, alias, body):
        allowed = {"base_url", "model", "api_key", "level", "mode", "policies", "semantic_refs",
                   "timeout", "tool_calls"}
        if (alias == "default" or not ALIAS.fullmatch(alias) or not isinstance(body, dict)
                or not body or body.keys() - allowed):
            raise invalid("Invalid route alias or settings. 'default' selects the active route.")
        with self._lock:
            profile = self.profiles.get(profile_id, active=True)
            old = profile.routes.get(alias)
            current = asdict(old) if old else {}
            level = body.get("level", 3 if old and old.gate3_enabled else 2 if old and old.gate2 else 1)
            mode = body.get("mode", old.on_sensitive if old else "redact")
            if type(level) is not int or level not in (1, 2, 3) or mode not in ("redact", "restore", "block"):
                raise invalid("Use protection level 1, 2, or 3 and mode redact or block.")
            if "policies" in body and "semantic_refs" in body:
                raise invalid("Use a semantic selection or inline policies.")
            refs = rule_ids(body.get("semantic_refs", () if "policies" in body else current.get("semantic_refs", ())))
            policies = body.get("policies", () if "semantic_refs" in body else current.get("gate3_policies", ()))
            if (not isinstance(policies, (list, tuple)) or (level == 3 and not (policies or refs))
                    or (level != 3 and (body.get("policies") or body.get("semantic_refs")))):
                raise invalid("Level 3 requires a semantic rule, group, or inline policy.")
            if level == 3 and refs:
                profile.semantic_library.resolve(refs)
            current.update({key: body[key] for key in ("base_url", "model", "timeout", "tool_calls") if key in body})
            current.update(gate2=level >= 2, gate3_policies=policies if level == 3 else (),
                           semantic_refs=refs if level == 3 else (),
                           on_sensitive="block" if mode == "block" else "redact",
                           api_key_env=None)
            changed_endpoint = False
            try:
                current["base_url"] = endpoint(current["base_url"])
                changed_endpoint = old is not None and old.base_url != current["base_url"]
                if changed_endpoint or "api_key" in body:
                    current["credential_id"] = None
                candidate = Route(**current)
            except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
                raise invalid("The upstream URL, model, or route options are invalid.") from None
            # 更换上游地址时，必须明确提供新密钥或传空字符串清除旧密钥。
            if changed_endpoint and old.credential_id and "api_key" not in body:
                raise invalid("When changing the upstream URL, supply its key or explicitly clear it.")
            key = None
            if "api_key" in body and body["api_key"] != "":
                key = self.accounts.save_upstream_key(profile_id, candidate.base_url, body["api_key"])
                current["credential_id"] = key
            db = self.profiles.db(profile_id)
            try:
                routes = {name: asdict(route) for name, route in profile.routes.items()}
                routes[alias] = current
                updated = self.profiles.update(profile_id, {
                    "config_version": profile.config_version, "routes": routes,
                    "active_route": profile.active_route or next(iter(routes)),
                })
            except Exception:
                if key:
                    db.delete_upstream_key(key)
                raise
            # 配置保存成功后再删除旧密钥，确保保存失败时原路由仍可用。
            if old and old.credential_id and old.credential_id != updated.routes[alias].credential_id:
                db.delete_upstream_key(old.credential_id)
            return self.summary(alias, updated.route(alias))

    # 将指定路由设为当前模型。
    def activate(self, profile_id, body):
        if not isinstance(body, dict) or body.keys() != {"alias"} or not isinstance(body["alias"], str):
            raise invalid("Supply a route alias.")
        with self._lock:
            profile = self.profiles.get(profile_id, active=True)
            alias = body["alias"]
            profile.route(alias)
            self.profiles.update(profile_id, {"active_route": alias, "config_version": profile.config_version})
        return {"active_route": alias}

    # 删除指定账号的一条上游路由。
    def remove(self, profile_id, alias):
        with self._lock:
            profile = self.profiles.get(profile_id, active=True)
            old = profile.route(alias)
            routes = {name: asdict(route) for name, route in profile.routes.items() if name != alias}
            active = profile.active_route if profile.active_route in routes else next(iter(routes), None)
            self.profiles.update(profile_id, {
                "config_version": profile.config_version, "routes": routes, "active_route": active,
            })
            if old.credential_id:
                self.profiles.db(profile_id).delete_upstream_key(old.credential_id)
        return {"active_route": active}

    # 返回用于管理界面的路由摘要。
    @staticmethod
    def summary(alias, route):
        return {
            "alias": alias, "base_url": route.base_url, "model": route.model,
            "level": 3 if route.gate3_enabled else 2 if route.gate2 else 1,
            "mode": route.on_sensitive,
            "policies": route.gate3_policies, "semantic_refs": route.semantic_refs,
            "has_api_key": route.credential_id is not None,
            "timeout": route.timeout, "tool_calls": route.tool_calls,
        }
