"""文件提取与规则扫描分离；复杂文档将来可返回多个 TextDocument。"""
from pathlib import Path
from typing import Protocol

from .models import TextDocument


class Extractor(Protocol):
    def extract(self, path: Path) -> list[TextDocument]: ...


class TextExtractor:
    def __init__(self, encoding: str = "utf-8-sig", max_bytes: int = 10 * 1024 * 1024):
        if max_bytes <= 0:
            raise ValueError("max_bytes 必须为正数")
        self.encoding = encoding
        self.max_bytes = max_bytes

    # 读取支持的文本文件并返回供检测器使用的文档列表。
    def extract(self, path: Path) -> list[TextDocument]:
        if path.suffix.lower() in {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".pdf"}:
            raise ValueError("此文档类型需要专用提取器，目前仅支持文本文件")
        with path.open("rb") as stream:
            raw = stream.read(self.max_bytes + 1)
        if len(raw) > self.max_bytes:
            raise ValueError("文件超过配置的大小限制")
        text = raw.decode(self.encoding, errors="strict")
        if "\x00" in text:
            raise ValueError("文件含 NUL 字符，不能作为普通文本扫描")
        return [TextDocument(str(path.resolve()), text)]
