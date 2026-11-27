"""Evaluate all PrivacyNER-Bench rows with the primary prompts for each language."""

import argparse
import json
from collections import Counter
from pathlib import Path

from detection.gate2_ner import NERDetector, UIEModel

from .scoring import print_metrics, score_rows, summarize

HERE = Path(__file__).resolve()
PROJECT = HERE.parents[4]
DATASET = PROJECT / "datasets" / "PrivacyNER-Bench"
DEFAULT_OUTPUT = HERE.parents[1] / "results" / "privacyner_bench" / "language_matched.json"


class BenchmarkSchema:
    """Restrict backend inference to this benchmark's five prompts."""

    def __init__(self, model, prompt_types):
        self.model = model
        self.prompts = tuple(prompt_types)

    def predict(self, texts, *, prompts=None):
        return self.model.predict(texts, prompts=self.prompts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=("auto", "cpu", "gpu:0"), default="auto")
    parser.add_argument("--min-confidence", type=float, default=0.5)
    parser.add_argument("--model", type=Path, help="Local UIE-M checkpoint directory")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.model is None:
        args.output = args.output or DEFAULT_OUTPUT
        evaluate(UIEModel(device=args.device), args, "uie-m-base")
        return

    checkpoint = args.model.resolve()
    args.output = args.output or DEFAULT_OUTPUT.with_name(f"language_matched_{checkpoint.name}.json")
    model = UIEModel(device=args.device, checkpoint=checkpoint)
    label = checkpoint.relative_to(PROJECT) if checkpoint.is_relative_to(PROJECT) else checkpoint
    evaluate(model, args, str(label))


def evaluate(model, args, model_label):
    path = DATASET / "data" / "privacyner_bench.jsonl"
    with path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    catalog = json.loads((DATASET / "entities.json").read_text(encoding="utf-8"))["types"]
    languages = ("zh", "en")
    if any(row["lang"] not in languages for row in rows):
        raise ValueError("PrivacyNER-Bench contains an unsupported language")
    total = {kind: Counter() for kind in ("tp", "fp", "fn")}
    results = {}
    samples = {}
    for lang in languages:
        schema = {entry["prompts"][lang][0]: kind for kind, entry in catalog.items()}
        subset = [row for row in rows if row["lang"] == lang]
        detector = NERDetector(BenchmarkSchema(model, schema), min_confidence=args.min_confidence)

        def predict(texts):
            return detector.detect_batch(texts, extra_prompt_types=schema)

        counts, predictions = score_rows(subset, predict, f"{path.name} [{lang}]", keep_samples=True)
        metrics = summarize(counts)
        print_metrics(lang, len(subset), metrics)
        results[lang] = {"schema": schema, "sample_count": len(subset), "metrics": metrics}
        for prediction, row in zip(predictions, subset):
            samples[row["id"]] = {
                **prediction, "lang": lang, "text": row["text"], "scenario": row["scenario"],
            }
            if "contrast_id" in row:
                samples[row["id"]]["contrast_id"] = row["contrast_id"]
        for key, counter in counts.items():
            total[key].update(counter)

    metrics = summarize(total)
    print_metrics("overall", len(rows), metrics)
    report = {
        "dataset": path.name, "model": model_label, "device": model.device,
        "min_confidence": args.min_confidence, "sample_count": len(rows), "metrics": metrics,
        "languages": results, "samples": [samples[row["id"]] for row in rows],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved predictions to {args.output}", flush=True)


if __name__ == "__main__":
    main()
