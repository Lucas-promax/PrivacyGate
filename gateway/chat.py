"""Chat Completions parsing and targeted field transformations."""

from dataclasses import dataclass
import json
import re

from .errors import GatewayError, invalid, upstream_error
from .privacy import PrivacyContext

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_BODY_OPTIONS = {
    "temperature", "top_p", "max_tokens", "max_completion_tokens", "n", "seed",
    "frequency_penalty", "presence_penalty", "logprobs", "top_logprobs", "parallel_tool_calls",
}
_REQUEST_FIELDS = _BODY_OPTIONS | {
    "model", "messages", "stream", "tools", "tool_choice", "stop", "thinking",
    "chat_template_kwargs", "response_format",
}
_RESPONSE_FIELDS = {
    "id", "object", "created", "model", "choices", "usage", "system_fingerprint",
    "service_tier", "prompt_logprobs", "prompt_token_ids",
}


@dataclass
class Field:
    owner: dict | list
    key: str | int
    kind: str

    def apply(self, context: PrivacyContext, *, outgoing: bool):
        self.owner[self.key] = context.transform(self.owner[self.key], self.kind, outgoing=outgoing)


def require(condition: bool, message: str):
    if not condition:
        raise invalid(message)


def identifier(value) -> bool:
    return isinstance(value, str) and bool(_IDENTIFIER.fullmatch(value))


def scan_metadata(value, context: PrivacyContext, *, outgoing: bool):
    if isinstance(value, str):
        context.transform(value, "metadata", outgoing=outgoing)
    elif isinstance(value, list):
        for child in value:
            scan_metadata(child, context, outgoing=outgoing)
    elif isinstance(value, dict):
        for key, child in value.items():
            context.transform(key, "metadata", outgoing=outgoing)
            scan_metadata(child, context, outgoing=outgoing)


def validate_options(options: dict):
    for name in _BODY_OPTIONS & options.keys():
        require(type(options[name]) in (int, float, bool) or options[name] is None, "Invalid request option.")
    if options.get("logprobs") or options.get("top_logprobs") is not None:
        raise invalid("Token-level output is not supported.")
    if "thinking" in options:
        thinking = options["thinking"]
        require(isinstance(thinking, dict) and thinking.keys() == {"type"}
                and thinking["type"] in ("enabled", "disabled"), "Unsupported thinking option.")
    if "chat_template_kwargs" in options:
        template = options["chat_template_kwargs"]
        require(isinstance(template, dict) and template.keys() <= {"enable_thinking"}
                and all(type(value) is bool for value in template.values()), "Unsupported chat template option.")
    if "tools" in options:
        require(isinstance(options["tools"], list), "Tools must be an array.")
        for tool in options["tools"]:
            require(isinstance(tool, dict) and tool.keys() == {"type", "function"} and tool["type"] == "function",
                    "Only function tool definitions are supported.")
            function = tool["function"]
            require(isinstance(function, dict) and function.keys() <= {"name", "description", "parameters", "strict"}
                    and identifier(function.get("name")), "Invalid function tool definition.")
    choice = options.get("tool_choice")
    if choice not in (None, "auto", "none", "required"):
        require(isinstance(choice, dict) and choice.keys() == {"type", "function"} and choice["type"] == "function"
                and isinstance(choice["function"], dict) and choice["function"].keys() == {"name"}
                and identifier(choice["function"]["name"]), "Invalid tool choice.")


def tool_fields(calls, fields: list[Field], structural: list):
    require(isinstance(calls, list), "tool_calls must be an array.")
    for call in calls:
        require(isinstance(call, dict) and call.keys() == {"id", "type", "function"}
                and call["type"] == "function" and identifier(call["id"]), "Invalid function tool call.")
        function = call["function"]
        require(isinstance(function, dict) and function.keys() == {"name", "arguments"}
                and identifier(function["name"]) and isinstance(function["arguments"], str),
                "Invalid function tool call.")
        try:
            require(isinstance(json.loads(function["arguments"]), dict), "Tool arguments must be a JSON object.")
        except (ValueError, RecursionError):
            raise invalid("Tool arguments must be a JSON object.") from None
        structural.extend((call["id"], function["name"]))
        fields.append(Field(function, "arguments", "tool_arguments"))


def message_fields(message, fields: list[Field], structural: list, *, response: bool = False):
    require(isinstance(message, dict), "Each message must be an object.")
    role = message.get("role")
    roles = ("assistant",) if response else ("user", "system", "developer", "assistant", "tool")
    require(role in roles, "Unsupported message role.")
    allowed = {"role", "content", "name"}
    if role == "assistant":
        allowed |= {"tool_calls", "reasoning_content", "refusal"}
    if role == "tool":
        allowed.add("tool_call_id")
        require(identifier(message.get("tool_call_id")), "A tool message requires a tool_call_id.")
        structural.append(message["tool_call_id"])
    require(message.keys() <= allowed, "Unsupported message field.")
    if "name" in message:
        require(identifier(message["name"]), "Invalid message name.")
        structural.append(message["name"])

    content = message.get("content")
    kind = {"user": "user", "tool": "tool_output", "assistant": "assistant"}.get(role, "text")
    if isinstance(content, str):
        fields.append(Field(message, "content", kind))
    elif isinstance(content, list):
        for part in content:
            require(isinstance(part, dict) and part.keys() == {"type", "text"}
                    and part["type"] == "text" and isinstance(part["text"], str),
                    "Only text content parts are supported.")
            fields.append(Field(part, "text", kind))
    else:
        require(role == "assistant" and content is None, "A text message is required.")
    for key in ("reasoning_content", "refusal"):
        if key in message and message[key] is not None:
            require(isinstance(message[key], str), "Invalid assistant text field.")
            fields.append(Field(message, key, "text"))
    if "tool_calls" in message and message["tool_calls"] is not None:
        tool_fields(message["tool_calls"], fields, structural)


class ChatCompletions:
    def validate(self, body: dict):
        require(isinstance(body, dict) and body.keys() <= _REQUEST_FIELDS, "Unsupported request field.")
        require(isinstance(body.get("model"), str) and bool(body["model"]), "A model alias is required.")
        require(body.get("stream", False) is False, "This endpoint supports non-streaming requests.")
        require(isinstance(body.get("messages"), list) and bool(body["messages"]), "A nonempty messages array is required.")

    def request(self, body: dict, context: PrivacyContext):
        fields = []
        structural = []
        for message in body["messages"]:
            message_fields(message, fields, structural)
        if "stop" in body:
            stop = body["stop"]
            if isinstance(stop, str):
                fields.append(Field(body, "stop", "metadata"))
            elif stop is not None:
                require(isinstance(stop, list) and all(isinstance(item, str) for item in stop), "Invalid stop option.")
                fields.extend(Field(stop, index, "metadata") for index in range(len(stop)))
        options = {key: value for key, value in body.items() if key not in {"model", "messages", "stream", "stop"}}
        validate_options(options)
        if not context.route.tool_calls and (
            body.get("tools") or body.get("tool_choice") not in (None, "none")
            or any(message["role"] == "tool" or message.get("tool_calls") for message in body["messages"])
        ):
            raise invalid("This model route does not support tool calls.")
        # Include complete JSON so rules can recognize credential-labelled fields.
        context.transform(json.dumps(options, ensure_ascii=False), "metadata", outgoing=True)
        scan_metadata([structural, options], context, outgoing=True)
        for field in fields:
            field.apply(context, outgoing=True)
        body["model"] = context.route.model
        body["stream"] = False
        return body

    def response(self, payload: dict, alias: str, context: PrivacyContext):
        # llama.cpp adds performance telemetry outside the Chat Completions schema.
        if isinstance(payload, dict):
            payload.pop("timings", None)
        fields = []
        structural = []
        try:
            require(payload.keys() <= _RESPONSE_FIELDS and isinstance(payload.get("choices"), list)
                    and bool(payload["choices"]), "Invalid completion.")
            for choice in payload["choices"]:
                require(isinstance(choice, dict) and choice.keys() <= {
                    "index", "message", "finish_reason", "logprobs", "stop_reason", "token_ids"
                }, "Invalid completion choice.")
                message_fields(choice.get("message"), fields, structural, response=True)
                require(context.route.tool_calls or not choice["message"].get("tool_calls"), "Unexpected tool call.")
                # Token/logprob representations can duplicate unprocessed response content.
                if choice.get("logprobs") is not None or choice.get("token_ids") is not None:
                    raise invalid("Token-level output is not supported.")
            if payload.get("prompt_logprobs") is not None or payload.get("prompt_token_ids") is not None:
                raise invalid("Token-level output is not supported.")
        except (GatewayError, AttributeError, TypeError, ValueError, RecursionError):
            raise upstream_error() from None

        payload["model"] = alias
        for field in fields:
            if field.kind == "tool_arguments":
                field.apply(context, outgoing=False)
            elif field.kind == "assistant":
                field.owner[field.key] = context.restore(field.owner[field.key])
        return payload
