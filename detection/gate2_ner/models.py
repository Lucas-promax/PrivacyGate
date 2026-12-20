"""Gate2 results use half-open character offsets in the original text."""
# 定义模型实体候选、检测结果和实体预测接口，区间采用原文字符偏移。

from dataclasses import dataclass
from typing import Protocol, Sequence


@dataclass(frozen=True)
class Candidate:
    prompt: str
    start: int
    end: int
    text: str
    score: float


@dataclass(frozen=True)
class Finding:
    entity_type: str
    start: int
    end: int
    confidence: float


class EntityModel(Protocol):
    def predict(
        self, texts: Sequence[str], *, prompts: Sequence[str] | None = None
    ) -> list[list[Candidate]]:
        """Return candidates in input order, with offsets relative to each text.

        An explicit prompt sequence replaces the backend's default schema for this batch.
        """
        ...
