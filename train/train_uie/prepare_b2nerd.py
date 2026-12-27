"""Inventory B2NERD labels or convert source-specific label selections to UIE JSONL."""

import argparse
import hashlib
import json
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "datasets" / "B2NERD" / "train"


# 读取指定来源的 B2NERD 数据记录。
def read_source(path):
    with path.open(encoding="utf-8-sig") as stream:
        rows = json.load(stream)
    if not isinstance(rows, list):
        raise ValueError(f"Expected a JSON array in {path}")
    return rows


# 确定实体在原始文本中的字符位置。
def resolve_span(sentence, entity):
    name = entity.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, "invalid"
    # 缺少标注位置时，只在实体原文唯一出现的情况下补齐区间。
    if "pos" not in entity:
        start = sentence.find(name)
        if start < 0:
            return None, "missing_surface"
        if sentence.find(name, start + 1) >= 0:
            return None, "ambiguous_surface"
        return (start, start + len(name)), "recovered"
    position = entity["pos"]
    if not isinstance(position, list) or len(position) != 2 or any(type(p) is not int for p in position):
        return None, "invalid"
    start, end = position
    if not 0 <= start < end <= len(sentence) or sentence[start:end] != name:
        return None, "invalid"
    return (start, end), "provided"


# 统计数据集中的实体标签及来源分布。
def inventory(root):
    result = {}
    for path in sorted(root.rglob("*.json")):
        rows = read_source(path)
        labels = Counter()
        spans_by_label = defaultdict(Counter)
        for row in rows:
            for entity in row["entities"]:
                label = entity["type"]
                labels[label] += 1
                _, status = resolve_span(row["sentence"], entity)
                spans_by_label[label][status] += 1
        result[path.relative_to(root).as_posix()] = {
            "sample_count": len(rows), "labels": dict(sorted(labels.items())),
            "spans_by_label": {label: dict(counts) for label, counts in sorted(spans_by_label.items())},
        }
    if not result:
        raise ValueError(f"No B2NERD source files in {root}")
    return result


# 生成用于文本去重的标识。
def text_key(text):
    normalized = " ".join(unicodedata.normalize("NFKC", text).split()).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).digest()


# 将来源标签映射到 UIE 提示词，按文本和提示词合并实体区间。
# 过滤无效或过长样本，按配置抽取负样本，再按文本划分训练集和验证集。
def prepare(root, mapping, *, max_seq_length, dev_fraction, negative_probability):
    examples = {}
    invalid_examples = set()
    stats = Counter()
    sources = {path.relative_to(root).as_posix(): path for path in root.rglob("*.json")}
    if not isinstance(mapping, dict) or not mapping or mapping.keys() - sources.keys():
        raise ValueError("Mapping must name existing source files relative to the training data directory")
    for source, label_prompts in sorted(mapping.items()):
        if not isinstance(label_prompts, dict) or not label_prompts or any(
            not isinstance(prompt, str) or not prompt.strip() for prompt in label_prompts.values()
        ):
            raise ValueError(f"Expected nonempty label-to-prompt mapping for {source}")
        rows = read_source(sources[source])
        observed = {entity["type"] for row in rows for entity in row["entities"]}
        if unknown := label_prompts.keys() - observed:
            raise ValueError(f"Unknown labels in {source}: {sorted(unknown)}")
        prompts = sorted(set(label_prompts.values()))
        for row in rows:
            sentence = row["sentence"]
            text = sentence.strip()
            trim = len(sentence) - len(sentence.lstrip())
            if not text:
                continue
            grouped = defaultdict(set)
            for entity in row["entities"]:
                prompt = label_prompts.get(entity["type"])
                if prompt is None:
                    continue
                span, status = resolve_span(sentence, entity)
                if span is None or span[0] < trim or span[1] - trim > len(text):
                    stats[status if span is None else "invalid"] += 1
                    # 标注有误的文本和提示词组合整组剔除，避免误作负样本。
                    invalid_examples.add((text, prompt))
                    continue
                stats[status] += 1
                # 多个来源标签可以映射到同一提示词，合并区间并扣除句首空白。
                grouped[prompt].add((span[0] - trim, span[1] - trim))
            for prompt in prompts:
                spans = grouped.get(prompt, set())
                if not spans:
                    draw = hashlib.sha256(f"{prompt}\0{text}".encode("utf-8")).digest()
                    if int.from_bytes(draw[:8], "big") / 2**64 >= negative_probability:
                        continue
                # Conservative bound with room for the UIE-M pair's special tokens.
                if len(text) + len(prompt) + 4 > max_seq_length:
                    stats["long_examples_skipped"] += 1
                    continue
                examples.setdefault((text, prompt), set()).update(spans)

    splits = {"train": [], "dev": []}
    for (text, prompt), spans in examples.items():
        if (text, prompt) in invalid_examples:
            stats["invalid_examples_skipped"] += 1
            continue
        # 只按归一化文本划分数据，确保同一句话的不同提示词留在同一组。
        draw = int.from_bytes(text_key(text)[:8], "big") / 2**64
        split = "dev" if draw < dev_fraction else "train"
        splits[split].append({
            "content": text, "prompt": prompt,
            "result_list": [
                {"text": text[start:end], "start": start, "end": end}
                for start, end in sorted(spans)
            ],
        })
    if not all(splits.values()):
        raise ValueError("Selection produced an empty train or dev split")
    return splits, dict(stats)


# 根据命令行选项执行标签统计或训练数据转换。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("inventory")
    audit.add_argument("--output", type=Path, required=True)
    convert = commands.add_parser("convert")
    convert.add_argument("--mapping", type=Path, required=True)
    convert.add_argument("--output-dir", type=Path, required=True)
    convert.add_argument("--max-seq-length", type=int, default=256)
    convert.add_argument("--dev-fraction", type=float, default=0.1)
    convert.add_argument("--negative-probability", type=float, default=0)
    args = parser.parse_args()
    if args.command == "inventory":
        data = inventory(args.data)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Inventoried {len(data)} sources and {sum(row['sample_count'] for row in data.values())} samples")
        return

    if not 0 < args.dev_fraction < 1 or not 0 <= args.negative_probability <= 1 or args.max_seq_length < 8:
        parser.error("Invalid split fraction, negative probability or sequence length")
    mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
    splits, stats = prepare(
        args.data, mapping, max_seq_length=args.max_seq_length,
        dev_fraction=args.dev_fraction, negative_probability=args.negative_probability,
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for split, rows in splits.items():
        with (args.output_dir / f"{split}.jsonl").open("w", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    print({**{split: len(rows) for split, rows in splits.items()}, **stats})


if __name__ == "__main__":
    main()
