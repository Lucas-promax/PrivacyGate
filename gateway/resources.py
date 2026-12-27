"""Lightweight startup checks, independent of the process working directory."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
UIE_FILES = ("config.json", "model_state.pdparams", "vocab.txt", "sentencepiece.bpe.model",
             "tokenizer_config.json", "special_tokens_map.json")
CORPORA = ("RedacBench/dataset.json", "PrivacyNER-Bench/data/privacyner_bench.jsonl",
           "pii-bench-zh/data/pii_bench_zh.jsonl", "B2NERD/manifest.json")


# 检查本地检测器环境、运行时及模型文件，返回需要处理的资源问题列表。
def check_resources(root=ROOT, *, local_models=True, desktop=False):
    root = Path(root)
    warnings = []

    # 检查一组文件是否存在、可读，并按需检查执行权限。
    def check(title, paths, hint, *, executable=False):
        bad = []
        for path in paths:
            try:
                if not path.is_file():
                    reason = "缺失或不可访问"
                elif executable and not os.access(path, os.X_OK):
                    reason = "不可执行"
                else:
                    with path.open("rb") as stream:
                        # 启动时只检查文件可读且非空，避免把大模型权重读入内存。
                        if stream.read(1):
                            continue
                    reason = "空文件"
            except OSError:
                reason = "无法读取"
            bad.append(f"{path.relative_to(root) if path.is_relative_to(root) else path}（{reason}）")
        if bad:
            suffix = f"（共 {len(bad)} 项）" if len(bad) > 6 else ""
            warnings.append(f"{title} · {hint}\n" + "、".join(bad[:6]) + suffix)

    if local_models:
        check("L2 环境", [root / "conda_envs/uie/bin/python"], "请检查 UIE 环境。", executable=True)
        check("L2 模型", [root / "models/uie-m-base" / name for name in UIE_FILES],
              "请用 models/scripts/uie/download_uie-m-base.py 补齐。")
        check("L3 模型", [root / "models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"],
              "请用 models/scripts/qwen3/download.py 补齐。")
        check("L3 启动脚本", [root / "models/scripts/qwen3/serve.sh"], "请恢复仓库启动脚本。")
        custom = os.environ.get("LLAMA_SERVER")
        if custom:
            if not shutil.which(custom):
                warnings.append("L3 服务 · LLAMA_SERVER 指向的程序不可执行，请检查路径。")
        else:
            runtime = root / "runtimes/llama.cpp"
            hint = "请检查 models/scripts/qwen3/download_llama_cpp.sh 安装结果。"
            check("L3 服务", [runtime / "bin/llama-server"], hint, executable=True)
            check("L3 运行库", [runtime / "cuda" / name for name in
                              ("libcudart.so.12", "libcublas.so.12", "libcublasLt.so.12")], hint)

    check("可选评测语料", [root / "datasets" / name for name in CORPORA],
          "仅影响相关训练或评测，不影响日常对话。")
    corpus = root / "datasets/B2NERD"
    try:
        manifest = corpus / "manifest.json"
        if manifest.is_file():
            if manifest.stat().st_size > 1024 * 1024:
                raise ValueError
            entries = json.loads(manifest.read_text(encoding="utf-8"))["files"]
            if not isinstance(entries, dict) or not entries:
                raise ValueError
            paths = [Path(name) for name in entries]
            if any(path.is_absolute() or ".." in path.parts for path in paths):
                raise ValueError
            check("可选训练语料", [corpus / "train" / path for path in paths],
                  "请用 datasets/download_b2nerd.py 补齐，不影响日常对话。")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        warnings.append("无法读取 datasets/B2NERD/manifest.json，请检查语料清单格式及权限。")
    if desktop:
        spec = find_spec("Pinyin2Hanzi")
        if spec and spec.origin:
            check("拼音词库", [Path(spec.origin).parent / "data" / name for name in ("dag_char.json", "dag_phrase.json")],
                  "请重新安装 Pinyin2Hanzi 或改用系统输入法。")
        else:
            warnings.append("拼音词库 · 请安装 Pinyin2Hanzi 或改用系统输入法。")
    return warnings
