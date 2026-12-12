import argparse
from pathlib import Path

import httpx
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion

from .agent import Agent, ChatClient
from .config import load_settings
from .sessions import SessionStore
from .workspace import Workspace

COMMANDS = [
    ("/model", "[别名]", "查看模型列表，或切换到指定模型"),
    ("/sessions", "", "查看所有会话"),
    ("/session", "ID", "切换会话及其绑定的工作区"),
    ("/new", "", "在当前工作区新建会话，沿用当前模型"),
    ("/pwd", "", "显示当前会话的工作区路径"),
    ("/help", "", "显示所有对话指令及说明"),
    ("/exit", "", "退出 MiniAgent"),
    ("/quit", "", "退出 MiniAgent，与 /exit 相同"),
]
HELP = "\n".join(f"{name + (' ' + args if args else ''):<18} {description}" for name, args, description in COMMANDS)


class CommandCompleter(Completer):
    """根据整个 /命令前缀持续过滤候选，不处理普通对话及命令参数。"""
    def get_completions(self, document, complete_event):
        prefix = document.text_before_cursor
        if not prefix.startswith("/") or any(c.isspace() for c in prefix):
            return
        for name, args, description in COMMANDS:
            if name.startswith(prefix):
                yield Completion(name, start_position=-len(prefix),
                                 display_meta=(args + " " + description).strip())


def show_sessions(store):
    """接收会话存储，将所有会话摘要打印到终端，无返回值。"""
    sessions = store.list()
    if not sessions:
        print("暂无会话")
    for session in sessions:
        print(f"{session['id']}  {session['model']}  {session['title']}  {session['workspace']}")


def request_error(response):
    """Only display known gateway codes, never an arbitrary upstream response body."""
    try:
        code = response.json()["error"]["code"]
    except (ValueError, TypeError, KeyError, RecursionError):
        code = None
    messages = {
        "review_edit_requested": "已停止本次请求。请修改输入或相关文件后重发，已执行的工具操作不会撤销。",
        "review_expired": "人工确认已超时或断开，当前请求未发送。请检查网关登录状态。",
        "privacy_blocked": "隐私策略已阻断请求，请修改敏感内容后重发。",
        "unsafe_content": "工具参数或结构化字段含敏感内容或占位符，已阻断。请使用安全参数。",
        "invalid_api_key": "接入令牌无效，请检查账号状态和 MiniAgent 的接入令牌。",
    }
    if isinstance(code, str) and code in messages:
        return messages[code]
    return f"模型请求失败：HTTP {response.status_code}，请检查配置和服务端。"


def run():
    """解析启动参数并运行对话循环，处理模型和会话命令。"""
    parser = argparse.ArgumentParser(description="MiniAgent：在当前目录打开 coding agent")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--session-list", action="store_true", help="显示所有会话")
    group.add_argument("--delete-session", metavar="ID", help="删除指定会话（保留工作区文件）")
    group.add_argument("--session", metavar="ID", help="直接进入指定会话")
    args = parser.parse_args()
    store = SessionStore()
    if args.session_list:
        show_sessions(store)
        return
    if args.delete_session:
        store.delete(args.delete_session)
        print("会话已删除，工作区文件保留")
        return
    settings = load_settings()
    current_root = Path.cwd().resolve()
    if args.session:
        session = store.load(args.session)
        Workspace(session["workspace"])
        if session["model"] not in settings["models"]:
            raise ValueError("该会话模型已从配置移除")
    else:
        session = store.create(current_root, settings["default_model"])
    terminal = PromptSession(completer=CommandCompleter(), complete_while_typing=True)
    print("MiniAgent · " + session["workspace"])
    print(HELP)
    while True:
        try:
            text = terminal.prompt(f"[{session['id']} | {session['model']}] > ").strip()
            if not text:
                continue
            command, _, value = text.partition(" ")
            value = value.strip()
            if command in {"/exit", "/quit"}:
                return
            if command == "/help":
                print(HELP)
            elif command == "/pwd":
                print(session["workspace"])
            elif command == "/sessions":
                show_sessions(store)
            elif command == "/session":
                candidate = store.load(value)
                Workspace(candidate["workspace"])
                if candidate["model"] not in settings["models"]:
                    raise ValueError("该会话模型已从配置移除")
                session = candidate
                print("工作区：" + session["workspace"])
                for message in session["messages"]:
                    if message["role"] == "assistant" and message.get("content"):
                        print("Agent: " + message["content"])
            elif command == "/new":
                session = store.create(session["workspace"], session["model"])
            elif command == "/model":
                settings = load_settings()
                if not value:
                    for alias, config in settings["models"].items():
                        print(f"{alias}: {config['model']}  {config['base_url']}")
                elif value not in settings["models"]:
                    raise ValueError("模型别名不存在，使用 /model 查看")
                else:
                    session["model"] = value
                    store.save(session)
            elif command.startswith("/"):
                print("未知命令，输入 /help 查看帮助")
            else:
                workspace = Workspace(session["workspace"])
                agent = Agent(ChatClient(settings["models"][session["model"]]), workspace, notify=print)
                messages = agent.turn(session["messages"], text)
                session["messages"] = messages
                if session["title"] == "新会话":
                    session["title"] = text.splitlines()[0][:50]
                store.save(session)
                print("Agent: " + (messages[-1].get("content") or "（无文本回复）"))
        except KeyboardInterrupt:
            print("\n已中断；文件工具已经完成的修改会保留。")
        except EOFError:
            return
        except httpx.HTTPStatusError as exc:
            print(request_error(exc.response))
        except httpx.HTTPError:
            print("模型连接失败或超时，请检查 base_url 和服务状态。")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            print(f"操作失败：{exc}")


def main():
    """命令行入口，启动失败时打印原因并以状态码 1 退出。"""
    try:
        run()
    except (ValueError, OSError) as exc:
        print(f"启动失败：{exc}")
        raise SystemExit(1) from None
