"""Map extraction prompts to stable entity types and filter model candidates."""

from typing import Mapping

from .models import Candidate, Finding

PROMPT_TYPES = {
    "姓名": "person",
    "手机号": "phone",
    "身份证号": "id_number",
    "地址": "address",
    "邮箱": "email",
    "银行卡号": "bank_card",
    "护照号码": "passport",
    "车牌号码": "license_plate",
}


# 验证候选实体的置信度和文本区间，返回换算至原文位置的检测结果。
def classify(
    text: str, candidate: Candidate, offset: int, min_confidence: float,
    prompt_types: Mapping[str, str],
) -> Finding | None:
    entity_type = prompt_types.get(candidate.prompt)
    if entity_type is None or not min_confidence <= candidate.score <= 1:
        return None
    start, end = candidate.start, candidate.end
    # 用窗口原文核对模型返回的位置，避免脱敏时替换到相邻字符。
    if not 0 <= start < end <= len(text) or text[start:end] != candidate.text:
        raise ValueError("UIE candidate offsets do not match the input")
    return Finding(entity_type, offset + start, offset + end, candidate.score)
