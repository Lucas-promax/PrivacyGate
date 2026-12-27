"""Score a UIE-M checkpoint per B2NERD language and label using PaddleNLP spans."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

import paddle
from paddlenlp.transformers import AutoTokenizer, UIEM
from paddlenlp.utils.tools import get_bool_ids_greater_than, get_span

from .upstream.utils import convert_example

MAX_LENGTH = 160


# 根据预测及真实结果数量计算精确率、召回率和 F1。
def metrics(counts):
    tp, predicted, gold = counts
    return {
        "tp": tp, "fp": predicted - tp, "fn": gold - tp,
        "precision": tp / predicted if predicted else 0.0,
        "recall": tp / gold if gold else 0.0,
        "f1": 2 * tp / (predicted + gold) if predicted + gold else 0.0,
    }


# 对评测样本进行实体抽取并统计各组指标。
@paddle.no_grad()
def evaluate(model, tokenizer, rows):
    counts = defaultdict(lambda: [0, 0, 0])
    samples = []
    for row in rows:
        encoded = convert_example(row, tokenizer, MAX_LENGTH, multilingual=True)
        outputs = model(
            input_ids=paddle.to_tensor([encoded["input_ids"]], dtype="int64"),
            position_ids=paddle.to_tensor([encoded["position_ids"]], dtype="int64"),
        )
        start_scores, end_scores = (output.numpy()[0] for output in outputs)
        predicted = get_span(get_bool_ids_greater_than(start_scores), get_bool_ids_greater_than(end_scores))
        gold_starts = get_bool_ids_greater_than(encoded["start_positions"])
        gold_ends = get_bool_ids_greater_than(encoded["end_positions"])
        gold = get_span(gold_starts, gold_ends)
        # 按分词后的起止位置精确匹配，未配对的标注端点也计入真实数量。
        numbers = len(predicted & gold), len(predicted), max(len(gold_starts), len(gold_ends))
        for key in ("overall", row["lang"], f"{row['lang']}/{row['entity_type']}"):
            for i, number in enumerate(numbers):
                counts[key][i] += number
        samples.append({
            "id": row["id"], "lang": row["lang"], "entity_type": row["entity_type"],
            "source": row["source"], "source_row": row["source_row"],
            "prediction_token_spans": sorted(predicted), "gold_token_spans": sorted(gold),
        })
    return {key: metrics(value) for key, value in sorted(counts.items())}, samples


# 加载指定 UIE 模型检查点并输出评测结果。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "gpu"), default="gpu")
    args = parser.parse_args()
    model_path = str(args.model.resolve())
    paddle.set_device(args.device)
    tokenizer = AutoTokenizer.from_pretrained(model_path)
    model = UIEM.from_pretrained(model_path)
    model.eval()
    with args.data.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    results, samples = evaluate(model, tokenizer, rows)
    report = {
        "model": str(args.model), "dataset": str(args.data), "sample_count": len(rows),
        "scoring": "PaddleNLP token spans, start and end probabilities > 0.5",
        "metrics": results, "samples": samples,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results["overall"]), flush=True)


if __name__ == "__main__":
    main()
