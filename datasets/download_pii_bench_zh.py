#!/usr/bin/env python3
"""Download PII Bench ZH and verify character offsets. Run in the uie env."""
import json
from pathlib import Path

from huggingface_hub import snapshot_download


# 校验下载数据的实体标注与原文字符偏移。
def verify(root):
    for name in ("pii_bench_zh.jsonl", "pii_bench_zh_chat.jsonl"):
        count = entities = 0
        with (root / "data" / name).open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                for entity in row["entities"]:
                    if row["text"][entity["start"]:entity["end"]] != entity["text"]:
                        raise ValueError(f"{name}:{line_number}: invalid entity offsets")
                count += 1
                entities += len(row["entities"])
        print(f"{name}: {count} samples, {entities} entities; offsets verified")


# 下载 PII Bench ZH 数据并执行完整性校验。
def main():
    root = Path(__file__).resolve().parent / "pii-bench-zh"
    snapshot_download(
        repo_id="wan9yu/pii-bench-zh",
        repo_type="dataset",
        local_dir=str(root),
        allow_patterns=["data/*.jsonl", "README.md", "LICENSE*"],
    )
    verify(root)
    print(f"Dataset saved to {root}")


if __name__ == "__main__":
    main()
