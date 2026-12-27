"""Flat extraction for short text; no Taskflow, long-text splitting or relations.

Example: python models/scripts/uie/infer_uie_manual.py --device auto/cpu/gpu:0.
"""
import argparse
import json
import os
import sys
from pathlib import Path

MODELS = Path(__file__).resolve().parents[2]
os.environ.setdefault("PPNLP_HOME", str(MODELS.parent / ".cache/paddlenlp"))

import paddle
from paddlenlp.transformers import ErnieMTokenizer, UIEM
from uie_device import select_device


# 根据模型输出的实体起止概率解码抽取结果。
def decode(text, ids, offsets, start_probs, end_probs, sep_id, threshold=0.5):
    # Exclude prompt and special tokens: offsets restart from zero for text_pair.
    first_sep = ids.index(sep_id)
    valid = [i for i, (start, end) in enumerate(offsets) if i > first_sep and end > start]
    starts = [i for i in valid if start_probs[i] > threshold]
    ends = [i for i in valid if end_probs[i] > threshold]
    # Match each end to the closest preceding predicted start (UIE's greedy rule).
    pairs = {}
    s = e = 0
    while s < len(starts) and e < len(ends):
        if starts[s] <= ends[e]:
            # 同一个终点对应多个候选起点时，后写入的起点距离更近。
            pairs[ends[e]] = starts[s]
            if starts[s] == ends[e]:
                e += 1
            s += 1
        else:
            e += 1
    result = []
    for end_token, start_token in sorted(pairs.items()):
        start, end = offsets[start_token][0], offsets[end_token][1]
        result.append({
            "text": text[start:end], "start": start, "end": end,
            "probability": float(start_probs[start_token] * end_probs[end_token]),
        })
    return result


# 加载本地 UIE 模型，对示例文本执行手工推理流程。
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=["auto", "cpu", "gpu:0"], default="auto")
    args = parser.parse_args()
    device = select_device(args.device)
    print(f"Using {device}", file=sys.stderr)
    path = str(MODELS / "uie-m-base")
    tokenizer = ErnieMTokenizer.from_pretrained(path)
    model = UIEM.from_pretrained(path)
    model.eval()
    text = "联系人张三，手机号13812345678，邮箱zhangsan@example.com。"
    prompts = ["姓名", "手机号", "邮箱"]
    encoded = tokenizer(
        text=prompts, text_pair=[text] * len(prompts),
        # Match Taskflow's fixed padding for this legacy UIE-M checkpoint.
        padding="max_length", max_length=512, truncation=False,
        return_position_ids=True, return_offsets_mapping=True,
    )
    if any(len(ids) > 512 for ids in encoded["input_ids"]):
        raise ValueError("Example supports at most 512 tokens; split longer text first")
    with paddle.no_grad():
        start_probs, end_probs = model(
            input_ids=paddle.to_tensor(encoded["input_ids"], dtype="int64"),
            position_ids=paddle.to_tensor(encoded["position_ids"], dtype="int64"),
        )
    starts, ends = start_probs.numpy(), end_probs.numpy()
    result = {}
    for i, prompt in enumerate(prompts):
        result[prompt] = decode(
            text, encoded["input_ids"][i], encoded["offset_mapping"][i],
            starts[i], ends[i], tokenizer.sep_token_id,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
