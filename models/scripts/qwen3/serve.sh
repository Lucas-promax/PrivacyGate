#!/usr/bin/env bash
# 根据本地权重及环境变量配置启动千问推理服务，监听回环地址。
set -euo pipefail

project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
runtime_dir="$project_dir/runtimes/llama.cpp"
weights="$project_dir/models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"

if [[ -n "${LLAMA_SERVER:-}" ]]; then
    server=$LLAMA_SERVER
    if ! command -v -- "$server" >/dev/null; then
        printf 'LLAMA_SERVER is unavailable at %s.\n' "$server" >&2
        exit 1
    fi
else
    server="$runtime_dir/bin/llama-server"
    cuda_runtime="$runtime_dir/cuda"
    if [[ ! -x "$server" || ! -f "$cuda_runtime/libcudart.so.12" ||
          ! -f "$cuda_runtime/libcublas.so.12" || ! -f "$cuda_runtime/libcublasLt.so.12" ]]; then
        printf 'Install llama.cpp with bash models/scripts/qwen3/download_llama_cpp.sh.\n' >&2
        exit 1
    fi
    export LD_LIBRARY_PATH="$cuda_runtime${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
if [[ ! -f "$weights" ]]; then
    printf 'Download the model with models/scripts/qwen3/download.py.\n' >&2
    exit 1
fi

if [[ -d /usr/lib/wsl/lib ]]; then
    export LD_LIBRARY_PATH="/usr/lib/wsl/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

# 默认仅开放推理接口，显式设置 GATE3_WEBUI=1 才启用网页界面。
webui=--no-webui
if [[ "${GATE3_WEBUI:-0}" == 1 ]]; then
    webui=--webui
fi

exec "$server" \
    --model "$weights" --alias qwen3-4b-instruct-2507 \
    --host 127.0.0.1 --port "${GATE3_PORT:-8080}" \
    --ctx-size "${GATE3_CONTEXT:-8192}" --parallel 1 \
    --threads 8 --threads-batch 8 \
    --batch-size "${GATE3_BATCH:-64}" --ubatch-size "${GATE3_UBATCH:-32}" --gpu-layers "${GATE3_GPU_LAYERS:-99}" \
    --no-context-shift --no-cache-prompt --cache-ram 0 "$webui" --offline
