import json
from pathlib import Path

import httpx
import pytest

from miniagent.agent import Agent, ChatClient, Hooks
from miniagent.sessions import SessionStore
from miniagent.workspace import Workspace


@pytest.fixture
def workspace(tmp_path):
    """接收 pytest 临时目录，返回隔离的测试工作区。"""
    root = tmp_path / "workspace"
    root.mkdir()
    return Workspace(root)


def test_files(workspace):
    """验证中文文件读写和精确替换。"""
    workspace.execute("write_file", {"path": "中文/a.txt", "content": "你好"})
    assert workspace.read("中文/a.txt") == "你好"
    workspace.execute("replace_text", {"path": "中文/a.txt", "old": "你好", "new": "世界"})
    with pytest.raises(ValueError):
        workspace.execute("replace_text", {"path": "中文/a.txt", "old": "不存在", "new": "x"})
    assert workspace.read("中文/a.txt") == "世界"


def test_workspace_escape(workspace, tmp_path):
    """验证文件工具拒绝越界路径、符号链接越界和硬链接写入。"""
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (workspace.root / "link").symlink_to(tmp_path, target_is_directory=True)
    for path in ["../outside.txt", str(outside), "link/outside.txt"]:
        with pytest.raises(ValueError):
            workspace.execute("write_file", {"path": path, "content": "bad"})
    assert outside.read_text() == "secret"
    (workspace.root / "hard").hardlink_to(outside)
    with pytest.raises(ValueError):
        workspace.execute("write_file", {"path": "hard", "content": "bad"})


def test_sessions(tmp_path):
    """验证会话保存、历史隔离、列举和删除。"""
    store = SessionStore(tmp_path / "sessions")
    a = store.create(tmp_path / "one", "local")
    b = store.create(tmp_path / "two", "deepseek")
    a["messages"].append({"role": "user", "content": "你好"})
    store.save(a)
    assert store.load(b["id"])["messages"] == []
    assert len(store.list()) == 2
    with pytest.raises(ValueError):
        store.delete("../../etc/passwd")
    original = store.path(a["id"]).read_bytes()
    store.delete(a["id"])
    store = SessionStore(tmp_path / "sessions")
    assert store.path(a["id"]).read_bytes() == original
    assert [s["id"] for s in store.list()] == [b["id"]]
    assert [s["id"] for s in store.list(hidden=True)] == [a["id"]]
    store.save(a)
    assert len(store.list()) == 1
    store.restore(a["id"])
    assert store.list()[0]["messages"] == a["messages"]
    assert not store.list(hidden=True)
    with pytest.raises(ValueError):
        store.restore("../../etc/passwd")


def test_hide_and_restore_cli(tmp_path, monkeypatch, capsys):
    from miniagent import cli

    store = SessionStore(tmp_path / "sessions")
    key = store.create(tmp_path, "local")["id"]
    monkeypatch.setattr(cli, "SessionStore", lambda: store)

    def run(*args):
        monkeypatch.setattr("sys.argv", ["miniagent", *args])
        cli.run()
        return capsys.readouterr().out

    run("--delete-session", key)
    assert key not in run("--session-list")
    assert key in run("--hidden-sessions")
    run("--restore-session", key)
    assert key in run("--session-list")


def test_protocol_and_tool_loop(workspace):
    """使用模拟 HTTP 服务验证模型到工具再到模型的完整调用。"""
    requests = []
    def handler(request):
        """接收模拟 HTTP 请求，校验协议并返回预设模型响应。"""
        data = json.loads(request.content)
        requests.append(data)
        assert str(request.url) == "http://local/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer EMPTY"
        if len(requests) == 1:
            message = {"role": "assistant", "content": None, "reasoning_content": "provider field",
                       "tool_calls": [{"id": "call_1", "type": "function", "function": {
                           "name": "write_file", "arguments": json.dumps({"path": "a.py", "content": "print('你好')"})}}]}
        else:
            assert data["messages"][-1]["tool_call_id"] == "call_1"
            assert data["messages"][-2]["reasoning_content"] == "provider field"
            message = {"role": "assistant", "content": "已写入"}
        return httpx.Response(200, json={"choices": [{"message": message}]})
    client = ChatClient({"base_url": "http://local/v1", "model": "test", "api_key": "EMPTY",
                         "extra_body": {"thinking": {"type": "disabled"}}}, httpx.MockTransport(handler))
    messages = Agent(client, workspace).turn([], "写个脚本")
    assert messages[-1]["content"] == "已写入"
    assert workspace.read("a.py") == "print('你好')"
    assert requests[0]["thinking"]["type"] == "disabled"


def test_hook_failure_blocks_tool(workspace):
    """验证 Hook 抛出异常后工具不会执行。"""
    class Block(Hooks):
        def tool_arguments(self, name, arguments):
            """模拟隐私策略阻断，接收工具参数并抛出异常。"""
            raise ValueError("blocked")
    agent = Agent(None, workspace, hooks=Block())
    state = {"messages": [{"role": "assistant", "tool_calls": [{"id": "1", "function": {
        "name": "write_file", "arguments": '{"path":"x", "content":"bad"}'}}]}]}
    with pytest.raises(ValueError, match="blocked"):
        agent._tools(state)
    assert not (workspace.root / "x").exists()


def test_loop_budget(workspace):
    """验证模型反复调用工具时会触发次数上限。"""
    class Loop:
        config = {"model": "test"}
        def complete(self, request):
            """接收请求并返回固定工具调用，以模拟持续循环。"""
            return {"role": "assistant", "content": None, "tool_calls": [{"id": "x", "function": {
                "name": "read_file", "arguments": '{"path":"missing"}'}}]}
    with pytest.raises(ValueError, match="上限"):
        Agent(Loop(), workspace, max_steps=2).turn([], "循环")


@pytest.mark.parametrize("command", [
    "rm -rf .", "git reset --hard", "git clean -fd", "git diff --output=x", "git -c x=y status",
    "cat a > ../b", "ls; rm a", "ls | sh", "echo $(rm a)", "python -c 'print(1)'",
    "rg --pre sh text", "bash -c ls", "/bin/ls", "ls ../", "chmod 777 a", "curl example.com",
])
def test_shell_guard(workspace, command):
    """接收危险命令用例，验证命令检查会拒绝执行。"""
    from miniagent.shell import validate
    with pytest.raises(ValueError):
        validate(command, workspace)


def test_shell_execution(workspace):
    """验证允许的只读命令可以执行并返回退出码。"""
    result = workspace.execute("shell", {"command": "pwd"})
    assert str(workspace.root) in result
    assert "exit_code=0" in result
    from miniagent.shell import validate
    assert "--no-textconv" in validate("git diff --stat", workspace)


def test_tui_switches_models_and_sessions(tmp_path, monkeypatch, capsys):
    """模拟终端输入，验证模型切换、新建及恢复会话。"""
    from miniagent import cli
    store = SessionStore(tmp_path / "sessions")
    other_root = tmp_path / "other"
    other_root.mkdir()
    other = store.create(other_root, "local")
    start_root = tmp_path / "start"
    start_root.mkdir()
    monkeypatch.chdir(start_root)
    monkeypatch.setattr(cli, "SessionStore", lambda: store)
    monkeypatch.setattr(cli, "load_settings", lambda: {
        "default_model": "local", "models": {"local": {"model": "a", "base_url": "http://local/v1"},
                                                  "deepseek": {"model": "b", "base_url": "http://other/v1"}}})
    lines = iter(["/model deepseek", "/new", "/session " + other["id"], "/exit"])
    class Terminal:
        def __init__(self, **kwargs):
            """接收模拟终端初始化参数，无需连接实际终端。"""
            pass
        def prompt(self, text):
            """接收提示文本，返回下一条预设命令。"""
            return next(lines)
    monkeypatch.setattr(cli, "PromptSession", Terminal)
    monkeypatch.setattr("sys.argv", ["miniagent"])
    cli.run()
    sessions = store.list()
    assert len(sessions) == 3
    assert len([s for s in sessions if s["model"] == "deepseek"]) == 2
    assert str(other_root) in capsys.readouterr().out
    assert store.load(other["id"])["model"] == "local"


def test_session_start_and_pwd(tmp_path, monkeypatch, capsys):
    """命令行恢复已有会话，/pwd 显示其工作区且不会新建会话。"""
    from miniagent import cli
    store = SessionStore(tmp_path / "sessions")
    root = tmp_path / "project"
    root.mkdir()
    session = store.create(root, "local")
    monkeypatch.setattr(cli, "SessionStore", lambda: store)
    monkeypatch.setattr(cli, "load_settings", lambda: {"default_model": "local", "models": {"local": {}}})
    commands = iter(["/pwd", "/exit"])
    class Terminal:
        def __init__(self, **kwargs):
            """接收模拟终端初始化参数，无需连接实际终端。"""
            pass
        def prompt(self, text):
            """接收提示文本，返回下一条预设命令。"""
            return next(commands)
    monkeypatch.setattr(cli, "PromptSession", Terminal)
    monkeypatch.setattr("sys.argv", ["miniagent", "--session", session["id"]])
    cli.run()
    assert len(store.list()) == 1
    assert str(root) in capsys.readouterr().out.splitlines()


def test_api_key_uses_settings_only(monkeypatch):
    """密钥只读取 api_key 字段，不从环境变量回退。"""
    from miniagent.config import api_key
    monkeypatch.setenv("MINIAGENT_TEST_API_KEY", "environment-key")
    assert api_key({"api_key": "settings-key", "api_key_env": "MINIAGENT_TEST_API_KEY"}) == "settings-key"
    with pytest.raises(ValueError, match="API Key 未配置"):
        api_key({"api_key_env": "MINIAGENT_TEST_API_KEY"})
    for invalid in ("", "   ", None, 123):
        with pytest.raises(ValueError, match="API Key 未配置"):
            api_key({"api_key": invalid})


def test_loopback_model_can_omit_api_key():
    def handler(request):
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "你好"}}]})

    client = ChatClient({"base_url": "http://127.0.0.1:8787/v1", "model": "protected-chat"},
                        httpx.MockTransport(handler))
    assert client.complete({"messages": []})["content"] == "你好"


@pytest.mark.parametrize("prefix, expected", [
    ("/", ["/model", "/sessions", "/session", "/new", "/pwd", "/help", "/exit", "/quit"]),
    ("/p", ["/pwd"]), ("/s", ["/sessions", "/session"]),
    ("/se", ["/sessions", "/session"]), ("/x", []),
    ("/model local", []), ("解释 main.py", []),
])
def test_command_completion(prefix, expected):
    """输入斜杠后持续按前缀过滤，补全替换完整指令。"""
    from prompt_toolkit.document import Document
    from prompt_toolkit.completion import CompleteEvent
    from miniagent.cli import CommandCompleter
    completions = list(CommandCompleter().get_completions(Document(prefix), CompleteEvent()))
    assert [item.text for item in completions] == expected
    assert all(item.start_position == -len(prefix) for item in completions)


def test_help_covers_all_commands():
    from miniagent.cli import COMMANDS, HELP
    assert len(HELP.splitlines()) == len(COMMANDS)
    for command, args, description in COMMANDS:
        assert command in HELP and description in HELP


def test_tui_sends_plain_input_unchanged(tmp_path, monkeypatch):
    """路径和 @ 字符均作为普通输入，不做本地解析或文件读取。"""
    from miniagent import cli
    store = SessionStore(tmp_path / "sessions")
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(cli, "SessionStore", lambda: store)
    monkeypatch.setattr(cli, "load_settings", lambda: {"default_model": "local", "models": {"local": {}}})
    text = '解释 src/main.py，邮件地址为 user@example.test，@missing.txt 也只是文本'
    commands = iter([text, "/exit"])
    class Terminal:
        def __init__(self, **kwargs):
            assert kwargs["complete_while_typing"] is True
        def prompt(self, prompt):
            return next(commands)
    class FakeAgent:
        def __init__(self, *args, **kwargs):
            pass
        def turn(self, history, message):
            assert message == text
            return [{"role": "user", "content": message}, {"role": "assistant", "content": "收到"}]
    monkeypatch.setattr(cli, "PromptSession", Terminal)
    monkeypatch.setattr(cli, "Agent", FakeAgent)
    monkeypatch.setattr("sys.argv", ["miniagent"])
    cli.run()
    assert store.list()[0]["messages"][0]["content"] == text


def test_workspace_file_management(workspace):
    workspace.execute("create_directory", {"path": ".hidden/sub"})
    workspace.execute("write_file", {"path": ".hidden/sub/a.txt", "content": "你好"})
    workspace.execute("copy_path", {"source": ".hidden", "destination": "copy"})
    workspace.execute("move_path", {"source": "copy/sub/a.txt", "destination": "renamed.txt"})
    assert workspace.read("renamed.txt") == "你好"
    assert workspace.read(".hidden/sub/a.txt") == "你好"
    workspace.execute("delete_path", {"path": "copy"})
    assert not (workspace.root / "copy").exists()
    workspace.execute("delete_path", {"path": "renamed.txt"})
    assert not (workspace.root / "renamed.txt").exists()


@pytest.mark.parametrize("name,args", [
    ("delete_path", {"path": "."}),
    ("delete_path", {"path": "dir/.."}),
    ("move_path", {"source": ".", "destination": "renamed"}),
    ("copy_path", {"source": ".", "destination": "copy"}),
    ("create_directory", {"path": "../escape"}),
    ("copy_path", {"source": "dir", "destination": "../escape"}),
    ("move_path", {"source": "dir", "destination": "../escape"}),
    ("delete_path", {"path": "../outside"}),
    ("copy_path", {"source": "dir", "destination": "dir/nested"}),
])
def test_management_boundaries(workspace, name, args):
    (workspace.root / "dir").mkdir()
    with pytest.raises(ValueError):
        workspace.execute(name, args)


def test_management_does_not_follow_external_links(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "data"
    secret.write_text("unchanged")
    workspace.execute("create_directory", {"path": "dir"})
    (workspace.root / "dir/link").symlink_to(outside, target_is_directory=True)
    workspace.execute("copy_path", {"source": "dir", "destination": "copied"})
    assert (workspace.root / "copied/link").is_symlink()
    with pytest.raises(ValueError):
        workspace.execute("write_file", {"path": "copied/link/data", "content": "bad"})
    workspace.execute("delete_path", {"path": "dir/link"})
    workspace.execute("delete_path", {"path": "copied"})
    assert secret.read_text() == "unchanged"


def test_delete_hardlink_preserves_external_file(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("unchanged")
    (workspace.root / "hard").hardlink_to(outside)
    workspace.execute("delete_path", {"path": "hard"})
    assert outside.read_text() == "unchanged"


def test_local_review_feedback():
    from miniagent.cli import request_error
    for code, hint in (("review_edit_requested", "重发"), ("review_expired", "超时"),
                       ("unsafe_content", "工具参数"), ("privacy_blocked", "阻断")):
        response = httpx.Response(422, json={"error": {"code": code, "message": "PRIVATE"}})
        assert hint in request_error(response)
        assert "PRIVATE" not in request_error(response)
    assert "HTTP 502" in request_error(httpx.Response(502, text="broken"))


def test_fallback_warns_without_changing_history(workspace):
    notices = []
    def respond(request):
        return httpx.Response(200, headers={"X-PrivacyGate-Fallback": "raw"}, json={
            "choices": [{"message": {"role": "assistant", "content": "OK"}}]})
    client = ChatClient({"base_url": "http://127.0.0.1:8787/v1", "model": "default"},
                        httpx.MockTransport(respond))
    agent = Agent(client, workspace, notify=notices.append)
    history = agent.turn([], "hello")
    history = agent.turn(history, "continue")
    assert [item["content"] for item in history] == ["hello", "OK", "continue", "OK"]
    assert len(notices) == 2 and "原文" in notices[0]


def test_recent_ten_shared_sessions(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    created = [store.create(tmp_path, "local") for _ in range(10)]
    created[0]["messages"].append({"role": "user", "content": "保留此会话"})
    store.save(created[0])
    store.create(tmp_path, "local")
    assert len(store.list()) == 10
    assert store.path(created[1]["id"]).exists()
    assert store.list(hidden=True)[0]["id"] == created[1]["id"]
    store.restore(created[1]["id"])
    assert len(store.list()) == 10
    assert store.list()[0]["id"] == created[1]["id"]
    assert store.list(hidden=True)[0]["id"] == created[2]["id"]
    assert store.load(created[0]["id"])["messages"][0]["content"] == "保留此会话"


def test_desktop_stream_uses_provider_config_and_accumulates_tools():
    from miniagent.desktop import DesktopClient

    def response(request):
        assert str(request.url) == "https://example.test/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer sample"
        assert json.loads(request.content)["stream"]
        chunks = [{"tool_calls":[{"index":0, "id":"t1", "function":{"name":"read_", "arguments":'{"path":'}}]},
                  {"tool_calls":[{"index":0, "function":{"name":"file","arguments":'"a"}'}}]}]
        data = "".join("data: "+json.dumps({"choices":[{"delta":d,"finish_reason":"tool_calls" if i else None}]})
                       +"\n\n" for i,d in enumerate(chunks))
        return httpx.Response(200, text=data+"data: [DONE]\n\n")

    client = DesktopClient(dict(base_url="https://example.test/v1", api_key="sample"), httpx.MockTransport(response))
    result = client.complete({"model":"sample"})
    assert result["tool_calls"][0]["function"] == {"name":"read_file","arguments":'{"path":"a"}'}
