"""Per-profile semantic rules and reusable, ordered groups."""

from dataclasses import asdict, dataclass, field
import re
from uuid import uuid4

from .errors import GatewayError, invalid


ITEM_ID = re.compile(r"[0-9a-f]{32}")


# 校验语义规则引用 ID 列表。
def rule_ids(value):
    if (not isinstance(value, (list, tuple))
            or any(not isinstance(key, str) or not ITEM_ID.fullmatch(key) for key in value)
            or len(set(value)) != len(value)):
        raise invalid("Select distinct semantic rule or group IDs.")
    return tuple(value)


# 校验单条语义规则或规则组的字段。
def _entry(kind, source):
    value_key = "text" if kind == "rules" else "rule_ids"
    if not isinstance(source, dict) or source.keys() != {"name", value_key}:
        raise invalid("Supply a name and content for the semantic entry.")
    name = source["name"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80 or len(name.splitlines()) != 1:
        raise invalid("The semantic entry name must contain 1–80 characters on one line.")
    if kind == "rules":
        text = source["text"]
        if not isinstance(text, str) or not text.strip():
            raise invalid("A semantic rule must contain an instruction.")
        return {"name": name.strip(), "text": text.strip()}
    members = rule_ids(source["rule_ids"])
    if not members:
        raise invalid("A semantic group must contain at least one rule.")
    return {"name": name.strip(), "rule_ids": members}


@dataclass(frozen=True)
class SemanticLibrary:
    rules: dict = field(default_factory=dict)
    groups: dict = field(default_factory=dict)

    # 将配置数据解析为语义规则库。
    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or data.keys() != {"rules", "groups"}:
            raise invalid("Invalid semantic library.")
        entries = {}
        for kind, items in data.items():
            if not isinstance(items, dict) or any(not isinstance(key, str) or not ITEM_ID.fullmatch(key) for key in items):
                raise invalid("Invalid semantic library IDs.")
            entries[kind] = {key: _entry(kind, value) for key, value in items.items()}
        rules, groups = entries["rules"], entries["groups"]
        if rules.keys() & groups.keys() or any(set(group["rule_ids"]) - rules.keys() for group in groups.values()):
            raise invalid("A semantic group must reference existing rules.")
        return cls(rules, groups)

    # 按引用顺序展开规则及规则组，返回有效规则文本。
    def resolve(self, refs):
        # 同一规则可能被多个组引用，按首次出现的位置去重。
        ordered = {}
        for key in rule_ids(refs):
            if key in self.rules:
                members = (key,)
            elif key in self.groups:
                members = self.groups[key]["rule_ids"]
            else:
                raise invalid("A selected semantic rule or group does not exist.")
            for member in members:
                ordered[member] = self.rules[member]["text"]
        return tuple(ordered.values())

    # 返回供管理界面展示的规则及规则组。
    def items(self):
        result = asdict(self)
        for group in result["groups"].values():
            group["rule_ids"] = list(group["rule_ids"])
        return result


# 根据操作参数更新并校验语义规则库。
def update_library(store, profile_id, kind, method, key=None, body=None):
    if kind not in {"rules", "groups"}:
        raise GatewayError(404, "semantic_entry_not_found", "Unknown type of semantic entry.")
    profile = store.get(profile_id, active=True)
    data = profile.semantic_library.items()
    if method == "POST":
        key = uuid4().hex
    elif key not in data[kind]:
        raise GatewayError(404, "semantic_entry_not_found", "No such semantic rule or group.")
    if method == "DELETE":
        used = any(key in route.semantic_refs for route in profile.routes.values())
        used |= kind == "rules" and any(key in group["rule_ids"] for group in data["groups"].values())
        if used:
            raise GatewayError(409, "semantic_in_use", "This entry is used by a route or semantic group.")
        del data[kind][key]
    else:
        data[kind][key] = body
    updated = store.update(profile_id, {"config_version": profile.config_version, "semantic_library": data})
    return updated.semantic_library.items()
