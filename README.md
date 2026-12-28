# PrivacyGate

PrivacyGate 是本地隐私网关。MiniAgent 等客户端把请求发给网关，网关在本机检查和脱敏，再转发给你选的上游模型；支持 OpenAI 兼容的 Chat Completions 非流式与流式（SSE）输出。回复中的可回填占位符会在本地还原。账号、上游路由、语义规则、测试台、静态扫描与运行日志均可在 Python 桌面程序中管理。

## 1. 安装

以下命令在项目根目录运行，适用于 Linux x86-64 或带图形支持的 WSL2（WSLg）。先准备 Conda。只用 **L1 规则检测**（或通过远端路由作为检测模型）时，安装桌面和网关依赖即可。

```bash
conda create -y -p ./conda_envs/gate python=3.11 pip
./conda_envs/gate/bin/python -m pip install -r gateway/requirements.txt -r gui/requirements.txt
```

**在本地使用 L2 或 L3**，还需要安装本地 UIE 和下载权重。下列依赖使用仓库提供的 Paddle 构建，网关默认用 CPU 运行 UIE。下载需要 `curl`。

```bash
conda create -y -p ./conda_envs/uie python=3.10 pip
conda install -y -p ./conda_envs/uie -c conda-forge cudatoolkit=11.8 cudnn=8.9.7.29
./conda_envs/uie/bin/python -m pip install -r models/scripts/uie/requirements.txt -r gateway/requirements.txt
./conda_envs/uie/bin/python models/scripts/uie/download_uie-m-base.py
```

**在本地使用 L3**，再安装 llama.cpp 和本地千问。预编译安装脚本适用于带兼容 NVIDIA 驱动的 Linux x86-64 或 WSL2，需有 `bash`、`curl`、`tar`、`sha256sum` 和 `flock`。千问权重约 2.5 GB。[千问部署说明](models/scripts/qwen3/README.md)

```bash
bash models/scripts/qwen3/download_llama_cpp.sh
./conda_envs/gate/bin/python models/scripts/qwen3/download.py --source modelscope
```

## 2. 启动桌面程序并配置

```bash
./conda_envs/gate/bin/python -m gui
```

1. 在「我的账号」注册或登录。桌面程序默认在本机启动网关，接入地址显示在「网关总览」。
2. 在「上游路由」添加实际使用的模型。填写提供商的 **Base URL、实际模型名和 API Key**，保存并设为当前路由。Base URL 填 API 根地址，例如提供商给你的 `/v1` 地址。可以保存多条路由并随时切换。
3. 在「网关总览」为当前路由选检测等级。**L1** 检查邮箱、凭证等格式明确的内容，**L2** 增加实体检测（默认使用本地 UIE，也可在「我的账号」切换检测模型），**L3** 再用千问（或所选检测模型）检测并改写语义线索。使用 L3 前，在「语义规则」新建规则或规则组，再回总览勾选。首次使用本地 L2/L3 会加载本地模型，也可以先点「预热检测器」。
4. 选择「出站脱敏 · 正文回填」或「出站命中即阻断」。回填适用于可恢复的占位符，语义泛化的内容无法自动还原。

桌面程序还提供以下实用页面：
- **双向测试台**：在本地模拟出站脱敏与回填，不调用上游模型。
- **仓库静态扫描**：扫描本地代码仓库中的敏感信息。
- **Debug 调试台 / 运行日志**：抓取并对照请求链路、查看网关运行日志。
- **账号管理**：管理本地账号配置与权限。

「我的账号 → 隐私处理设置」可配置 Gate 3 失败时的处理方式。默认「忽视并发送」会把原文重新交给 L1/L2 处理后转发。选「人工修改」会暂停失败的请求，供你查看判断结果，再决定继续发送或回客户端改写。

如果端口 `8787` 已被占用，可用 `./conda_envs/gate/bin/python -m gui --port 8789` 启动，客户端也要填写新端口。账号配置和数据库默认保存在项目根目录的 `.privacygate/`。

## 3. 接入 MiniAgent 或其他客户端

在「我的账号 → Harness 接入令牌」点击「生成接入令牌」。令牌全文只在生成时显示。实际提供商的 API Key 留在「上游路由」。

| 客户端字段 | 填写值 |
| --- | --- |
| Base URL | `http://127.0.0.1:8787/v1`，或网关总览显示的地址 |
| Model | `default`，使用当前上游路由 |
| API Key | 刚生成的 `pgh_` 接入令牌 |
| 协议 | OpenAI 兼容的 Chat Completions（支持流式与非流式） |

使用仓库自带的 MiniAgent 时，可以用 `./conda_envs/gate/bin/python -m pip install -e ./MiniAgent` 安装。在 `MiniAgent/.miniagent/settings.json` 中填入以下配置。已有配置时，把 `privacygate` 条目加入现有的 `models` 即可。

```json
{
  "default_model": "privacygate",
  "models": {
    "privacygate": {
      "base_url": "http://127.0.0.1:8787/v1",
      "model": "default",
      "api_key": "替换为生成的接入令牌"
    }
  }
}
```

在你希望 MiniAgent 操作的目录运行 `<项目绝对路径>/conda_envs/gate/bin/miniagent`（或使用 MiniAgent 的桌面 GUI）。如果已有会话正在用其他模型，输入 `/model privacygate` 切换。

## 4. 验证和排查

- **先在本地测试。** 打开「双向测试台」，选择 L1，输入 `请给 demo@example.com 写一封会议提醒。`，运行出站检测。保留模拟回复中的占位符，再运行正文回填。这里不调用上游模型。选择 L3 时，可点「查看逐步检测详情」查看发给检测模型的提示词和原始输出。
- **再检查真实请求。** 在「Debug 调试台」开启原文抓取，从客户端发送一条测试消息。刷新并选中请求，就能对照原始输入、外发内容、上游回复和最终返回内容。
- **模型未就绪或请求异常。** 检查「运行日志」以及对应环境和权重是否安装完整，再点「预热检测器」。只安装了基础依赖时，可以切回 L1 使用。
