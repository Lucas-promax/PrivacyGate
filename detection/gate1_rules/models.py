"""检测器与文本提取器共享的数据结构。位置为字符偏移，结束位置不包含。"""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class TextDocument:
    path: str
    text: str
    # 后续文档提取器可以用 section 表示页、幻灯片或工作表。
    section: str | None = None


@dataclass(frozen=True)
class Finding:
    file: str
    entity_type: str
    rule_id: str
    status: str
    confidence: float
    start: int
    end: int
    line: int
    column: int
    end_line: int
    end_column: int
    reason: str
    section: str | None = None

    category: str = "custom"

    def to_dict(self):
        """序列化位置与依据，不携带原始秘密。"""
        return asdict(self)
