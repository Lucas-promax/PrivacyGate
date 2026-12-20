#!/usr/bin/env python3
"""Download and verify the original RedacBench JSON. Run in the uie env."""

import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from huggingface_hub import hf_hub_download


# 下载 RedacBench 原始 JSON 数据并执行校验。
def main():
    project = Path(__file__).resolve().parents[1]
    destination = Path(__file__).resolve().parent / "RedacBench" / "dataset.json"
    downloaded = Path(
        hf_hub_download(
            repo_id="hyunjunian/RedacBench",
            repo_type="dataset",
            filename=destination.name,
            revision="dd0559e5044ba57e2957b07757f7fca8b1c26036",
            cache_dir=project / ".cache" / "huggingface" / "hub",
        )
    )

    with downloaded.open(encoding="utf-8") as stream:
        data = json.load(stream)
    policies, texts = data["policies"], data["texts"]
    counts = len(policies), len(texts), sum(len(row["propositions"]) for row in texts)
    if counts != (187, 514, 8053):
        raise ValueError(f"Unexpected RedacBench counts (policies, texts, propositions): {counts}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp_dir:
        staged = Path(temp_dir) / destination.name
        shutil.copyfile(downloaded, staged)
        staged.replace(destination)
    print(f"Saved {destination} ({counts[0]} policies, {counts[1]} texts, {counts[2]} propositions)")


if __name__ == "__main__":
    main()
