"""Run Gate2 over text and map window-local spans back to the original input."""

from typing import Mapping, Sequence

from .entities import PROMPT_TYPES, classify
from .models import EntityModel, Finding

_WINDOW_CHARS = 256
_OVERLAP_CHARS = 96
_BATCH_WINDOWS = 1


class NERDetector:
    # 接收实体模型和最低置信度阈值，初始化检测器。
    def __init__(self, model: EntityModel, *, min_confidence: float = 0.5):
        if not 0 <= min_confidence <= 1:
            raise ValueError("min_confidence must be between 0 and 1")
        self._model = model
        self._min_confidence = min_confidence

    # 对单条文本执行实体检测，返回原文中的实体区间。
    def detect(
        self, text: str, *, extra_prompt_types: Mapping[str, str] | None = None
    ) -> list[Finding]:
        return self.detect_batch([text], extra_prompt_types=extra_prompt_types)[0]

    # 将长文本切成重叠窗口，按批次调用实体模型。
    # 将窗口内的命中换算回原文坐标并去重，结果顺序与输入一致。
    def detect_batch(
        self, texts: Sequence[str], *, extra_prompt_types: Mapping[str, str] | None = None
    ) -> list[list[Finding]]:
        prompt_types = PROMPT_TYPES
        if extra_prompt_types:
            for prompt, entity_type in extra_prompt_types.items():
                if not prompt.strip() or not entity_type.strip():
                    raise ValueError("Prompts and entity types must be nonempty")
            prompt_types = {**PROMPT_TYPES, **extra_prompt_types}
        extra_prompts = tuple(prompt_types) if prompt_types.keys() != PROMPT_TYPES.keys() else None
        findings: list[dict[tuple[int, int, str], Finding]] = [{} for _ in texts]
        windows = []
        for index, text in enumerate(texts):
            if not text.strip():
                continue
            # 相邻窗口重叠 96 个字符，让跨边界的实体有机会完整出现在一个窗口内。
            for offset in range(0, len(text), _WINDOW_CHARS - _OVERLAP_CHARS):
                window = text[offset:offset + _WINDOW_CHARS]
                if window.strip():
                    windows.append((index, offset, window))
                    if len(windows) == _BATCH_WINDOWS:
                        self._collect(windows, findings, prompt_types, extra_prompts)
                        windows.clear()
                if offset + _WINDOW_CHARS >= len(text):
                    break
        if windows:
            self._collect(windows, findings, prompt_types, extra_prompts)
        return [[by_span[key] for key in sorted(by_span)] for by_span in findings]

    # 将窗口内预测区间换算为原文区间并汇总结果。
    def _collect(self, windows, findings, prompt_types, prompts):
        texts = [window for _, _, window in windows]
        predictions = self._model.predict(texts, prompts=prompts) if prompts else self._model.predict(texts)
        if len(predictions) != len(windows):
            raise ValueError("Model result count does not match the input count")
        for (index, offset, window), candidates in zip(windows, predictions):
            for candidate in candidates:
                finding = classify(window, candidate, offset, self._min_confidence, prompt_types)
                if finding is None:
                    continue
                key = finding.start, finding.end, finding.entity_type
                # 重叠窗口可能重复命中同一实体，只保留置信度最高的一次。
                previous = findings[index].get(key)
                if previous is None or previous.confidence < finding.confidence:
                    findings[index][key] = finding
