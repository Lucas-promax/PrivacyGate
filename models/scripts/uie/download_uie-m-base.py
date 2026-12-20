#!/usr/bin/env python3
"""Download official PaddleNLP v2.8.1 UIE-M assets with MD5 verification.

Usage: conda activate /home/lenovo/PrivacyGate/conda_envs/uie
       python models/scripts/uie/download_uie-m-base.py
Existing verified files are skipped; partial downloads can be resumed.
"""
import hashlib
from pathlib import Path
import subprocess

# Source: PaddlePaddle/PaddleNLP v2.8.1,
# paddlenlp/taskflow/information_extraction.py, UIETask.resource_files_urls.
BASE = "https://bj.bcebos.com/paddlenlp/taskflow/information_extraction/"
FILES = {
    "model_state.pdparams": ("uie_m_base_v1.1", "eb00c06bd7144e76343d750f5bf36ff6"),
    "config.json": ("uie_m_base", "f03de3ce1b83c13e7bee18e6f323d33f"),
    "vocab.txt": ("uie_m_base", "e6e1091c984592e72c4460e8eb25045e"),
    "special_tokens_map.json": ("uie_m_base", "8b3fb1023167bb4ab9d70708eb05f6ec"),
    "tokenizer_config.json": ("uie_m_base", "f144bd065ea90cc26eaa91197124bdcc"),
    "sentencepiece.bpe.model": ("uie_m_base", "bf25eb5120ad92ef5c7d8596b5dc4046"),
}


# 计算指定文件的 MD5 校验值。
def md5(path):
    digest = hashlib.md5()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


# 下载 UIE-M 所需模型文件并校验完整性。
def main():
    root = Path(__file__).resolve().parents[2] / "uie-m-base"
    root.mkdir(parents=True, exist_ok=True)
    for name, (folder, expected) in FILES.items():
        target = root / name
        if target.exists() and md5(target) == expected:
            print(f"Verified, skipping {name}", flush=True)
            continue
        partial = root / (name + ".part")
        subprocess.run([
            "curl", "--fail", "--location", "--retry", "5", "--retry-all-errors",
            "--connect-timeout", "30", "--speed-limit", "1024",
            "--speed-time", "120", "--continue-at", "-",
            "--output", str(partial), f"{BASE}{folder}/{name}",
        ], check=True)
        if md5(partial) != expected:
            raise RuntimeError(f"MD5 mismatch: {partial}; remove the .part file and retry")
        partial.replace(target)
        print(f"Downloaded and verified {name}", flush=True)
    print(f"Model saved to {root}")


if __name__ == "__main__":
    main()
