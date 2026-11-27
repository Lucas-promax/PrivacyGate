"""Exact typed-span scoring shared by Gate2 benchmarks."""

import sys
from collections import Counter
from dataclasses import asdict

BATCH_SIZE = 16


def score_rows(rows, predict_batch, label, *, keep_samples):
    print(f"Evaluating {label} ({len(rows)} samples)", file=sys.stderr, flush=True)
    counts = {"tp": Counter(), "fp": Counter(), "fn": Counter()}
    samples = []
    for offset in range(0, len(rows), BATCH_SIZE):
        batch = rows[offset:offset + BATCH_SIZE]
        results = predict_batch([row["text"] for row in batch])
        if len(results) != len(batch):
            raise ValueError("Prediction count does not match input batch")
        for row, findings in zip(batch, results):
            gold = set()
            for entity in row["entities"]:
                start, end = entity["start"], entity["end"]
                if not 0 <= start < end <= len(row["text"]) or row["text"][start:end] != entity["text"]:
                    raise ValueError(f"Invalid annotation offsets in {label}, sample {row['id']}")
                gold.add((entity["type"], start, end))
            predicted = {(f.entity_type, f.start, f.end) for f in findings}
            for key, spans in (("tp", gold & predicted), ("fp", predicted - gold), ("fn", gold - predicted)):
                counts[key].update(kind for kind, _, _ in spans)
            if keep_samples:
                samples.append({
                    "id": row["id"],
                    "predictions": [
                        {
                            **asdict(finding),
                            "text": row["text"][finding.start:finding.end],
                            "exact_match": (finding.entity_type, finding.start, finding.end) in gold,
                        }
                        for finding in findings
                    ],
                    "gold": row["entities"],
                })
        processed = offset + len(batch)
        if processed % (BATCH_SIZE * 16) == 0 and processed < len(rows):
            print(f"{label}: {processed}/{len(rows)}", file=sys.stderr, flush=True)

    return counts, samples


def summarize(counts):
    types = sorted(set().union(*counts.values()))
    metrics = {}
    for kind in [*types, "micro"]:
        tp, fp, fn = (
            sum(counter.values()) if kind == "micro" else counter[kind]
            for counter in counts.values()
        )
        precision = tp / (tp + fp) if tp + fp else 0
        recall = tp / (tp + fn) if tp + fn else 0
        f1 = 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 0
        metrics[kind] = dict(tp=tp, fp=fp, fn=fn, precision=precision, recall=recall, f1=f1)
    return metrics


def print_metrics(label, size, metrics):
    print(f"{label}: {size} samples", flush=True)
    print(f"{'type':<15} {'TP':>6} {'FP':>6} {'FN':>6} {'P':>7} {'R':>7} {'F1':>7}")
    for kind, entry in metrics.items():
        tp, fp, fn, precision, recall, f1 = entry.values()
        print(f"{kind:<15} {tp:6} {fp:6} {fn:6} {precision:7.3f} {recall:7.3f} {f1:7.3f}", flush=True)
