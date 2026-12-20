#!/usr/bin/env python3
"""Download the pinned Qwen3-4B-Instruct-2507 Q4_K_M GGUF using curl."""

import argparse
import fcntl
import hashlib
import subprocess
from pathlib import Path


MODEL = "Qwen3-4B-Instruct-2507"
FILENAME = f"{MODEL}-Q4_K_M.gguf"
REVISION = "18727206c51467496bfba014368bd0a30e97f411"
SOURCES = {
    "huggingface": f"https://huggingface.co/unsloth/{MODEL}-GGUF/resolve/{REVISION}/{FILENAME}",
    "modelscope": f"https://modelscope.cn/models/unsloth/{MODEL}-GGUF/resolve/master/{FILENAME}",
}
SIZE = 2_497_281_120
SHA256 = "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597"
WEIGHTS = Path(__file__).resolve().parents[2] / MODEL.lower() / FILENAME


# 检查本地权重文件的完整性。
def verified(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size != SIZE:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == SHA256


# 下载指定模型权重并校验文件。
def download(url: str) -> None:
    if verified(WEIGHTS):
        print(f"Verified {WEIGHTS}")
        return
    partial = WEIGHTS.with_suffix(".gguf.part")
    if not partial.is_file() or partial.stat().st_size < SIZE:
        subprocess.run(
            [
                "curl", "--fail", "--location", "--retry", "3", "--retry-all-errors",
                "--connect-timeout", "30", "--speed-limit", "1024", "--speed-time", "120",
                "--continue-at", "-", "--output", str(partial), url,
            ],
            check=True,
        )
    if not verified(partial):
        raise SystemExit(f"File size or SHA-256 mismatch. Remove {partial} and retry.")
    partial.replace(WEIGHTS)
    print(f"Downloaded and verified {WEIGHTS}")


# 解析下载参数并获取指定版本的量化模型权重。
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=SOURCES, default="huggingface")
    args = parser.parse_args()
    WEIGHTS.parent.mkdir(parents=True, exist_ok=True)
    with WEIGHTS.with_suffix(".gguf.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        download(SOURCES[args.source])


if __name__ == "__main__":
    main()
