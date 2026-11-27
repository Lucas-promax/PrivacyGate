"""Run exact typed-span evaluation on local PII Bench ZH."""

import argparse
import json
import random
from pathlib import Path

from detection.gate2_ner import NERDetector, UIEModel

from .scoring import print_metrics, score_rows, summarize

DATA = Path(__file__).resolve().parents[4] / "datasets" / "pii-bench-zh" / "data"
SPLITS = {"text": "pii_bench_zh.jsonl", "chat": "pii_bench_zh_chat.jsonl"}


def evaluate(detector, path, limit, seed, output=None, *, device=None, min_confidence=None):
    with path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    if limit is not None:
        rows = random.Random(seed).sample(rows, min(limit, len(rows)))

    counts, samples = score_rows(rows, detector.detect_batch, path.name, keep_samples=output is not None)
    metrics = summarize(counts)
    print_metrics(path.name, len(rows), metrics)

    if output is not None:
        report = {
            "dataset": path.name,
            "device": device,
            "min_confidence": min_confidence,
            "sample_count": len(samples),
            "sample_seed": seed if limit is not None else None,
            "metrics": metrics,
            "samples": samples,
        }
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Saved predictions to {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=("auto", "cpu", "gpu:0"), default="auto")
    parser.add_argument("--split", choices=("text", "chat", "all"), default="text")
    parser.add_argument("--limit", type=int, help="Sample this many rows per split. Default evaluates all rows.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--min-confidence", type=float, default=0.5)
    parser.add_argument("--output", type=Path, help="Write per-sample predictions and metrics as JSON.")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.output is not None and args.split == "all":
        parser.error("--output requires a single split")

    model = UIEModel(device=args.device)
    detector = NERDetector(model, min_confidence=args.min_confidence)
    print(f"device={model.device}, limit={args.limit}, seed={args.seed}, threshold={args.min_confidence}", flush=True)
    selected = SPLITS.values() if args.split == "all" else (SPLITS[args.split],)
    for filename in selected:
        evaluate(
            detector, DATA / filename, args.limit, args.seed, args.output,
            device=model.device, min_confidence=args.min_confidence,
        )


if __name__ == "__main__":
    main()
