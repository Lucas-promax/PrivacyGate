# Qwen3-4B-Instruct-2507 本地推理

Gate 3 使用 `Qwen3-4B-Instruct-2507-Q4_K_M.gguf`，通过 llama.cpp 提供 OpenAI 兼容 API 和内置聊天界面。

## 首次部署

以下命令在仓库根目录运行。预编译包适用于带兼容 NVIDIA 驱动的 Linux x86-64 和 WSL2。安装需要 `bash`、`curl`、`tar`、`sha256sum`、`flock` 和 Python 3.11 或更新版本。项目已有 `conda_envs/gate` 时，可以用 `conda_envs/gate/bin/python` 运行下载脚本。

```bash
bash models/scripts/qwen3/download_llama_cpp.sh
python3 -B models/scripts/qwen3/download.py --source modelscope
```

- `download_llama_cpp.sh` 下载并校验 llama.cpp `b12774` 和 CUDA `12.8` 运行包，安装到 `runtimes/llama.cpp/`。归档缓存在 `.cache/`，安装后可以清理。[llama.cpp 发布包](https://github.com/ggml-org/llama.cpp/releases/tag/b12774)
- `download.py` 下载约 2.50 GB 的 GGUF 到 `models/qwen3-4b-instruct-2507/`，支持 SHA-256 校验和断点续传。默认来源为 Hugging Face，`--source modelscope` 选择同一文件的镜像。[GGUF 文件](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/blob/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf)

## 启动

启用聊天页面和 API 时运行以下命令。

```bash
GATE3_WEBUI=1 bash models/scripts/qwen3/serve.sh
```

只启动 API 时运行 `bash models/scripts/qwen3/serve.sh`。前台启动后可用 `Ctrl+C` 停止服务。

| 用途 | 地址或设置 |
| --- | --- |
| 浏览器聊天页面 | [http://127.0.0.1:8080/](http://127.0.0.1:8080/) |
| OpenAI 兼容 API 根地址 | `http://127.0.0.1:8080/v1` |
| 模型 ID | `qwen3-4b-instruct-2507` |
| 服务状态 | `http://127.0.0.1:8080/health` |

网页和 API 由同一个 `llama-server` 进程提供，共用 `8080` 端口、同一份模型和一个推理槽。两者共用 **8192 token** 的单次请求上下文预算，其中包括系统提示、请求携带的历史消息、当前输入和生成输出。可以请求 `/props` 查看实际生效的 `default_generation_settings.n_ctx`。Qwen 官方标注原模型的原生上下文为 262,144 token。[Qwen 模型卡](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507#model-overview)

| 启动变量 | 默认值 | 作用 |
| --- | --- | --- |
| `GATE3_WEBUI` | `0` | 设为 `1` 启用内置网页 |
| `GATE3_PORT` | `8080` | 本地监听端口 |
| `GATE3_CONTEXT` | `8192` | 单个推理槽的上下文长度 |
| `GATE3_GPU_LAYERS` | `99` | 默认将这个模型的全部层卸载到 GPU |
| `LLAMA_SERVER` | `runtimes/llama.cpp/bin/llama-server` | 指定已有的 `llama-server`，其 CUDA 库由系统或 `LD_LIBRARY_PATH` 提供 |

服务默认仅监听 `127.0.0.1`，使用 batch 256、ubatch 128 和离线模式。网页直接与 Qwen 聊天。要执行 Gate 3 的两阶段 AR，可使用下方命令。

```bash
printf '%s' '下周做回归测试。报告将发给张三。' |
  conda_envs/gate/bin/python -B -m detection.gate3_llm --policy '隐藏人员姓名'
```

直接测试 OpenAI 兼容接口时可发送一条聊天请求。

```bash
curl --noproxy 127.0.0.1 -fsS http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-4b-instruct-2507","messages":[{"role":"user","content":"请回复你好"}],"max_tokens":32}'
```
