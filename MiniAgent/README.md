# MiniAgent

用于测试 PrivacyGate 的最小 Coding Agent。采用 LangGraph 驱动标准 Chat Completions 工具循环，支持 vLLM、DeepSeek 及兼容接口。

## 启动

在仓库根目录：

```bash
conda activate "$PWD/conda_envs/miniagent"
# 当前已安装；重新安装时执行：python -m pip install --no-deps -e ./MiniAgent
cd workspace1
miniagent
```

模型配置在安装目录下 `.miniagent/settings.json`（本项目为 `MiniAgent/.miniagent/settings.json`），不随启动目录变化。已生成示例配置；将本地模型名称改为 vLLM 实际服务名，或在 deepseek 配置的 `api_key` 字段填写密钥后通过 `/model deepseek` 切换。配置文件和会话记录不提交版本库。

```text
miniagent                       在当前目录创建会话
miniagent --session ID          [直接进入指定会话]
miniagent --session-list        列出所有会话
miniagent --delete-session ID   删除记录，保留工作区文件

/model                          显示已配置的模型别名
/model deepseek                 切换模型（可使用不同 base_url）
/pwd                            显示当前会话的工作区
/sessions                       列出会话
/session ID                     切换会话并使用其绑定的工作区
/new                            在当前会话的工作区新建会话
/help
/exit

读取 main.py 并解释
检查 "含空格的文件.txt"
```

每次启动建立一个新会话；同一工作区可有多个会话。模型、历史和工作区按会话保存。`/model` 会重新读取配置。文件路径直接写在对话中，输入原样发送，由模型按需调用工具读取。第一版使用非流式响应，无思考模式 UI；需要的协议参数通过模型的 `extra_body` 传入。vLLM 的 `enable_thinking` 取决于具体模型模板，不支持时删除该配置。服务端需配置支持该模型的 tool parser 和自动工具选择。

## 工具与边界

文件工具：列目录、读取 UTF-8 文件、创建/覆盖文件、唯一文本精确替换、创建目录、复制、移动/重命名、删除文件和递归删除目录。工作区内的隐藏文件和目录同样允许操作。禁止越过工作区，拒绝向已有硬链接写入，不允许删除或移动工作区根目录。复制/移动的目标必须不存在，需要覆盖时可先删除目标。目录复制保留符号链接，删除目录不跟随符号链接访问外部目标。不增加程序执行权限。

Shell 工具采用固定白名单与 `shell=False`，当前支持：

- `pwd`；`ls`（`-a/-l/-la/-al/-h/-lah/-1`）；`cat -n`；`head/tail -n`；`wc -l/-w/-c`。
- `rg`：`-n/-i/-l/-F/-w/--files/--hidden`。
- `git status/diff/log/show/ls-files`：支持常见只读选项，不支持配置覆盖、外部 diff、textconv 或分页器；不允许写出到文件。

明确禁止的类别包括删除（`rm/rmdir/unlink/shred`）、移动和复制（`mv/cp/install`）、任意文件写入（`touch/mkdir/truncate/tee`）、磁盘操作（`dd/mkfs/fdisk/parted/mount/umount`）、权限修改（`chmod/chown/chgrp`）、提权（`sudo/su/doas`）、进程与系统控制（`kill/pkill/killall/shutdown/reboot/poweroff/systemctl/service/crontab`）、解释器与间接执行（`bash/sh/zsh/fish/python/python3/node/perl/ruby/php/lua/awk/sed/eval/exec/env/xargs/find`）、网络与安装构建（`curl/wget/ssh/scp/rsync/pip/conda/npm/make`），以及所有其他不在白名单内的程序。禁止管道、重定向、命令组合、替换和展开。

命令在会话工作区执行，10 秒超时，返回最多 64 KiB 输出，不传递 API Key 环境变量。提示词同时约束禁止破坏、外传和绕过权限。

**按当前设计不使用操作系统沙箱。** 白名单、路径检查和提示词属于应用层防护，不能提供恶意并发文件替换等场景下的系统级隔离。Shell 暂不支持测试运行器或解释器；如需运行项目代码，应另行设计执行约束。

当前未实现 PrivacyGate 检测或脱敏，模型请求会包含用户输入和工具实际读取的文件内容；会话以本地 JSON 明文保存，请使用虚构数据测试。失败或中断不会撤销已经完成的文件修改。本版不提供并发操作同一会话的保障。

## 测试与依赖

```bash
# 激活 miniagent 环境后，在仓库根目录执行
python -m pytest MiniAgent/tests
python -m pip check
```

测试、依赖锁定文件都在 `MiniAgent/`。激活环境后，Python 字节码、pip 和 XDG 缓存使用根目录 `.cache/`；pytest 配置位于 `MiniAgent/pytest.ini`，通过同目录的 `conftest.py` 将测试缓存指向根目录 `.cache/pytest/miniagent/`。`.pytest_cache` 是 pytest 的可删除运行状态缓存，原有散落缓存已清理。

依赖复现：创建 Python 3.11 Conda 环境，执行 `pip install -r MiniAgent/requirements.lock`，再执行 `pip install --no-deps -e ./MiniAgent`。Conda 自身下载缓存由 Conda 管理，与 Agent 运行缓存分开。

核心依赖：LangGraph（MIT）、httpx（BSD-3-Clause）、prompt-toolkit（BSD-3-Clause），测试使用 pytest（MIT）。当前验证版本记录在锁文件中，没有下载模型权重。

调用设计和扩展接口见 [docs/design.md](docs/design.md)。
