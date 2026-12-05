# MiniAgent 使用说明

先激活环境，并进入要操作的工作区：

```bash
conda activate /home/lenovo/PrivacyGate/conda_envs/miniagent
cd /home/lenovo/PrivacyGate/workspace1
```

启动前，在 `MiniAgent/.miniagent/settings.json` 中配置模型的 `model` 和 `base_url`。外部模型还需要 `api_key`，连接本地 PrivacyGate 等无需鉴权的回环服务时可省略。配置文件路径相对于项目根目录。

## 终端命令

```text
miniagent                       [在当前目录打开，新建一个绑定当前目录的会话]
miniagent --help                 [显示启动命令帮助]
miniagent --session ID          [直接进入指定会话]
miniagent --session-list         [显示所有会话的 ID、模型、标题和工作区]
miniagent --delete-session ID    [删除指定会话记录，保留工作区文件]
```

`ID` 请替换为会话列表中的完整 12 位 ID。恢复已有会话可运行 `miniagent --session ID`，或在对话中输入 `/session ID`。

## 对话内命令

```text
/model                          [查看已配置的模型别名、模型名和接口地址]
/model local                    [切换到 local 模型，保留当前会话历史]
/model deepseek                 [切换到 deepseek 模型，保留当前会话历史]
/pwd                            [显示当前会话绑定的工作区]
/sessions                       [显示所有会话]
/session ID                     [切换到指定会话，同时切换到它绑定的工作区]
/new                            [在当前会话的工作区新建会话，沿用当前模型]
/help                           [显示对话内帮助]
/exit                           [退出 MiniAgent]
/quit                           [退出 MiniAgent，与 /exit 相同]
```

`local`、`deepseek` 是配置文件中的模型别名，可以自行增加或修改。`/model` 会重新读取模型配置。

## 对话与文件路径

```text
你好                            [直接输入文字，与模型对话]
解释 main.py                    [让模型按需调用工具读取并解释文件]
检查 "含空格的文件.txt"          [直接输入含空格的文件路径]
比较 a.py 和 b.py               [让模型读取并比较两个文件]
在 hello.py 中写一个问候函数     [让模型调用文件工具完成修改]
将 src 复制到 backup             [复制工作区内的文件或目录]
将 old.py 重命名为 new.py        [移动或重命名文件]
删除 temp 目录                  [递归删除工作区内目录]
查看当前目录有哪些文件          [让模型调用目录工具或受限 Shell]
```

直接在对话中输入文件路径，无需特殊引用语法；输入原样发送给模型，由模型按需调用工具。文件路径相对于当前会话的工作区，read_file 工具仅支持最多 64 KiB 的 UTF-8 文本。

## 操作提示

- 输入 `/` 自动显示所有命令；继续输入时按前缀过滤，例如 `/p` 只显示 `/pwd`。
- `Tab` 或方向键：选择候选命令。
- `Ctrl+C`：中断当前输入或调用，已经完成的文件修改会保留。
- `Ctrl+D`：输入为空时退出。
- 会话记录保存在 `MiniAgent/.miniagent/sessions/`，同一工作区可以有多个独立会话。
- Shell 仅支持白名单内的只读命令；文件修改使用文件工具，没有完全权限模式。具体限制见 [README](../README.md)。

工作区内允许创建、修改、复制、移动和删除文件、目录（包括隐藏文件）。不允许删除或移动工作区根目录，不允许读写外部文件；程序执行、测试运行和构建仍不开放。
