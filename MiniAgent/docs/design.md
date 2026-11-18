# MiniAgent 设计

`cli.py` 负责 TUI 和命令，普通对话原样提交模型；`sessions.py` 负责独立会话 JSON；`workspace.py` 负责受限文件工具；`shell.py` 负责命令检查与执行；`config.py` 从安装位置读取模型配置；`agent.py` 负责 HTTP 和 LangGraph 循环。

调用顺序为 `user → model → tool_calls → tool results → model → assistant`。每次请求带完整消息历史与 JSON Schema 工具定义。每条结果通过 `tool_call_id` 对应模型调用；多工具调用顺序执行。每轮最多 12 次模型请求、每次最多 16 个工具调用，防止循环失控。切换模型保留会话历史。协议使用 Chat Completions，不模拟 Claude/Codex 的私有内部协议。

不使用 LangChain 的模型封装，直接通过 httpx 处理 JSON，以保留 DeepSeek 的 `reasoning_content` 等兼容字段。`extra_body` 可以增加服务商参数，但不能覆盖核心 messages/model/tools 字段。不提供隐式失败重试，避免工具副作用被重复执行。

`Agent(client, workspace, hooks=None, notify=None, max_steps=12)` 可独立于 TUI 使用。`turn(history, text)` 返回完整消息历史，不修改传入历史。`ChatClient(config, transport=None)` 支持 MockTransport，离线测试不调用真实模型。

## PrivacyGate Hook

`Hooks` 默认原样返回，尚无检测功能：

- `model_request(request) -> request`：所有消息与工具结果发送前。
- `model_response(message) -> message`：模型返回后。
- `tool_arguments(name, arguments) -> arguments`：工具执行前，可阻断。
- `tool_result(name, result) -> result`：工具执行后，进入下一次模型请求前。

Hook 抛出异常则中断本轮，不自动绕过。未来可按工作区和会话实例注入不同 Hook；本版不额外实现 Gateway、Vault 或策略系统。base_url 可直接改为未来的 PrivacyGate OpenAI 兼容网关地址。

## 官方参考

- [LangGraph Quickstart](https://docs.langchain.com/oss/python/langgraph/quickstart)：显式 model/tools 节点循环。
- [DeepSeek Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/) 与 [Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/)：tool_call_id 关联和 reasoning_content 回传。
- [vLLM Tool Calling](https://docs.vllm.ai/en/stable/features/tool_calling/) 与 [Reasoning Outputs](https://docs.vllm.ai/en/stable/features/reasoning_outputs/)：服务端工具解析器和模板参数。

兼容性通过离线协议测试验证；尚未配置真实 vLLM/DeepSeek 凭证进行端到端联调。
