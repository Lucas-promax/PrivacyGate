"""Policy-conditioned redaction over an OpenAI-compatible model."""
# 第三层语义脱敏对外接口，导出语义改写器和模型客户端。

from .ar import AdversarialRedactor, RedactionError
from .openai_compat import ChatCompletionError, OpenAIChatClient

__all__ = ["AdversarialRedactor", "ChatCompletionError", "OpenAIChatClient", "RedactionError"]
