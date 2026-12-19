"""One desktop turn over newline-delimited JSON. Never log the input envelope."""
import json
import sys

import httpx

from .agent import Agent, ChatClient, Hooks, request_error
from .config import is_loopback
from .workspace import Workspace


def send(kind, value):
    print(json.dumps({"kind": kind, "value": value}), flush=True)


class DesktopHooks(Hooks):
    def tool_arguments(self, name, arguments):
        send("tool", [name, arguments])
        if name not in {"read_file", "list_directory", "shell"}:
            send("approve", [name, arguments])
            if json.loads(input()) is not True:
                raise PermissionError("declined")
        return arguments

    def tool_result(self, name, result):
        send("result", result)
        return result


class DesktopClient(ChatClient):
    """Speak standard Chat Completions to the selected provider."""

    def complete(self, request):
        if not self.config.get("stream", True):
            return super().complete(request)
        request["stream"] = True
        headers = self.headers()
        url = self.config["base_url"].rstrip("/") + "/chat/completions"
        with httpx.Client(timeout=360, transport=self.transport, trust_env=not is_loopback(self.config)) as client:
            with client.stream("POST", url, headers=headers, json=request) as response:
                if response.is_error:
                    response.read()
                response.raise_for_status()
                self.fallback = response.headers.get("x-privacygate-fallback", "")
                return self.collect(response.iter_lines())

    def collect(self, lines):
        message = {"role": "assistant", "content": ""}
        calls = {}
        finish = None
        for line in lines:
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                if not finish or (calls and finish != "tool_calls"):
                    break
                if calls:
                    message["tool_calls"] = [calls[i] for i in range(len(calls))]
                return message
            data = json.loads(raw)
            if "error" in data:
                raise ValueError("stream error")
            if not data["choices"]:
                continue
            choice = data["choices"][0]
            delta = choice["delta"]
            if data.get("privacygate"):
                self.fallback = ",".join(data["privacygate"])
            for field in ("content", "reasoning_content"):
                if delta.get(field):
                    message[field] = message.get(field, "") + delta[field]
                    if field == "content":
                        send("delta", delta[field])
            for call in delta.get("tool_calls") or []:
                index = call["index"]
                if type(index) is not int or not 0 <= index < 16:
                    raise ValueError("Invalid tool index")
                item = calls.setdefault(index, dict(id="", type="function", function=dict(name="", arguments="")))
                item["id"] += call.get("id") or ""
                for field in ("name", "arguments"):
                    item["function"][field] += call.get("function", {}).get(field) or ""
            finish = choice.get("finish_reason")
        raise ValueError("Incomplete stream")


def main():
    data = json.loads(input())
    agent = Agent(DesktopClient(data["config"]), Workspace(data["workspace"]), DesktopHooks(), lambda s: send("status", s))
    send("done", agent.turn(data["messages"], data["text"]))


if __name__ == "__main__":
    try:
        main()
    except httpx.HTTPStatusError as exc:
        send("error", request_error(exc.response))
    except PermissionError:
        send("error", "操作未获批准，已停止本轮。")
    except Exception as exc:
        send("failed", type(exc).__name__)
