"""Example: python models/scripts/uie/infer_uie_taskflow.py --device auto/cpu/gpu:0."""
import argparse
import json
import os
import sys
from pathlib import Path

MODELS = Path(__file__).resolve().parents[2]
os.environ.setdefault("PPNLP_HOME", str(MODELS.parent / ".cache/paddlenlp"))

from paddlenlp import Taskflow
from uie_device import select_device


# 使用 PaddleNLP Taskflow 加载模型并执行示例实体抽取。
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=["auto", "cpu", "gpu:0"], default="auto")
    args = parser.parse_args()
    device = select_device(args.device)
    print(f"Using {device}", file=sys.stderr)
    ner = Taskflow(
        "information_extraction",
        model="uie-m-base",
        task_path=str(MODELS / "uie-m-base"),
        schema=["姓名", "手机号", "邮箱"],
        device_id=0 if device == "gpu:0" else -1,
    )
    text = "联系人张三，手机号13812345678，邮箱zhangsan@example.com。"
    print(json.dumps(ner(text), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
