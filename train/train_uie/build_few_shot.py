"""Build the fixed B2NERD 5-shot UIE splits using reviewed negative sources."""

import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .prepare_b2nerd import DATA, read_source, resolve_span, text_key

ROOT = Path(__file__).resolve().parent
SEED = 42
MAX_LENGTH = 160
SPLITS = ("train", "dev", "test")
FOILS = {
    "organization": {"location", "brand", "vehicle_brand"},
    "location": {"organization", "event"},
    "product": {"brand", "vehicle_brand", "creative_work"},
    "creative_work": {"product", "event"},
    "disease": {"medication"},
    "medication": {"disease"},
    "brand": {"product", "organization"},
    "vehicle_brand": {"product", "organization"},
    "event": {"creative_work", "organization"},
    "person": {"organization", "creative_work"},
}


@dataclass(frozen=True)
class Sample:
    content: str
    key: bytes
    source: str
    row: int
    spans: tuple = ()
    labels: tuple = ()


# 根据输入样本确定数据划分。
def split_for(key):
    score = int.from_bytes(key[:8], "big") / 2**64
    return "train" if score < 0.25 else "dev" if score < 0.55 else "test"


# 生成用于实体表述去重的键。
def surface_key(text):
    return re.sub(r"[\W_]+", "", text.casefold())


# 检查样本是否符合长度限制。
def fits(text, prompt):
    return bool(text) and len(text) + len(prompt) + 4 <= MAX_LENGTH


# 根据配置判断正样本是否符合筛选条件。
def passes_filter(rule, source, row):
    allowed_rows = rule.get("allowed_rows")
    return (
        source in rule.get("allowed_sources", (source,))
        and (allowed_rows is None or row in allowed_rows.get(source, ()))
        and row not in rule.get("excluded_rows", {}).get(source, ())
    )


# 读取已审核的 B2NERD 数据并收集候选样本。
def collect(data, groups, review, filters):
    positives = defaultdict(list)
    source_labels = defaultdict(set)
    reviewed = {(item["source"], item["row"]): item for item in review}
    negatives = {}
    for path in sorted(data.glob("NER_*/*/train.json")):
        source = path.relative_to(data).as_posix()
        language = path.parent.parent.name.removeprefix("NER_")
        if language not in groups:
            continue
        for index, row in enumerate(read_source(path)):
            sentence = row["sentence"]
            content = sentence.strip()
            if not content or len(content) >= MAX_LENGTH:
                continue
            key = text_key(content)
            names = {entity["type"] for entity in row["entities"]}
            source_labels[language, key].update(names)
            sample = Sample(content, key, source, index)
            if (source, index) in reviewed:
                metadata = reviewed[source, index]
                # 人工审核结果按源文件和行号索引，再核对文本以防数据版本变化。
                if hashlib.sha256(content.encode()).hexdigest() != metadata["text_sha256"]:
                    raise ValueError(f"Reviewed negative source text changed: {source} row {index}")
                negatives[sample] = set(metadata["exclude_types"])
            if "http://" in content or "https://" in content:
                continue
            trim = len(sentence) - len(sentence.lstrip())
            for group in groups[language]:
                rule = filters.get(f"{language}/{group['type']}", {})
                labels = set(group["source_labels"])
                if not names & labels or not fits(content, group["prompt"]) or not passes_filter(rule, source, index):
                    continue
                entities = [entity for entity in row["entities"] if entity["type"] in labels]
                positions = [resolve_span(sentence, entity)[0] for entity in entities]
                if any(span is None or span[0] < trim or span[1] > trim + len(content) for span in positions):
                    continue
                spans = tuple(sorted({(start - trim, end - trim) for start, end in positions}))
                if any(left[1] > right[0] for left, right in zip(spans, spans[1:])):
                    continue
                if any(not surface_key(content[start:end]) for start, end in spans):
                    continue
                actual_labels = tuple(sorted(names & labels))
                positives[language, group["type"], split_for(key)].append(
                    Sample(content, key, source, index, spans, actual_labels)
                )
    if len(negatives) != len(reviewed):
        raise ValueError("Some reviewed negative rows could not be loaded")
    return positives, negatives, source_labels


# 按语言、实体类型和数据划分选取指定数量的正负样本。
# 优先满足稀有类别，限制单一来源占比，并排除跨组重复文本。
def select(data, config, review, filters):
    groups = config["languages"]
    positive_pool, negatives, observed = collect(data, groups, review, filters)
    # 为已审核的负样本预留文本，避免被正样本提前占用。
    reserved = {sample.key for sample in negatives}
    rng = random.Random(SEED)
    output = {split: [] for split in SPLITS}
    used_text = set()
    used_surfaces = defaultdict(set)
    negative_reuse = Counter()
    near_duplicates = {}
    for split in SPLITS:
        size = config["quotas_per_group"][split]
        for lang, language_groups in groups.items():
            # Fill the rarest labels first so common labels do not exhaust their candidates.
            order = sorted(language_groups, key=lambda g: len(positive_pool[lang, g["type"], split]))
            for group in order:
                kind = group["type"]
                key = lang, kind
                pool = positive_pool[lang, kind, split]
                rng.shuffle(pool)
                per_source = Counter()
                source_count = len({sample.source for sample in pool})
                chosen = 0
                ordered = sorted(pool, key=lambda sample: len(sample.content) < 18)
                # 先选不同的实体表述，数量不足时再允许相同实体出现在不同句子中。
                for allow_repeated in (False, True):
                    for candidate in ordered:
                        if candidate.key in reserved or candidate.key in used_text:
                            continue
                        surfaces = {surface_key(candidate.content[a:b]) for a, b in candidate.spans}
                        if not allow_repeated and surfaces & used_surfaces[key]:
                            continue
                        canonical = surface_key(candidate.content)
                        if canonical in near_duplicates:
                            continue
                        if per_source[candidate.source] >= (size["positive"] + 1) // 2 and source_count > 1:
                            continue
                        output[split].append((lang, group, candidate))
                        per_source[candidate.source] += 1
                        used_text.add(candidate.key)
                        used_surfaces[key].update(surfaces)
                        near_duplicates[canonical] = split
                        chosen += 1
                        if chosen == size["positive"]:
                            break
                    if chosen == size["positive"]:
                        break
                if chosen != size["positive"]:
                    raise ValueError(f"{lang}/{kind}/{split}: only {chosen} diverse positives available")

            for group in language_groups:
                kind = group["type"]
                pool = []
                for sample, exclude in negatives.items():
                    if not sample.source.startswith(f"NER_{lang}/") or split_for(sample.key) != split:
                        continue
                    if kind in exclude or not fits(sample.content, group["prompt"]):
                        continue
                    if set(group["source_labels"]) & observed[lang, sample.key]:
                        continue
                    # 忽略标点和大小写后相同的文本只能出现在同一数据划分中。
                    if near_duplicates.get(surface_key(sample.content), split) != split:
                        continue
                    pool.append((sample, bool(exclude & FOILS[kind])))
                rng.shuffle(pool)
                # 优先选含易混淆类型的负样本，同等条件下优先复用次数少的句子。
                ranked = sorted(pool, key=lambda pair: (not pair[1], negative_reuse[pair[0].key]))
                selected = ranked[:size["negative"]]
                if len(selected) != size["negative"]:
                    raise ValueError(f"{lang}/{kind}/{split}: only {len(selected)} reviewed negatives available")
                for sample, _ in selected:
                    output[split].append((lang, group, sample))
                    negative_reuse[sample.key] += 1
                    near_duplicates[surface_key(sample.content)] = split

    for rows in output.values():
        rng.shuffle(rows)
    return output


# 将选定数据及统计清单写入目标目录。
def write(output, selected):
    output.mkdir(parents=True, exist_ok=True)
    summary = {}
    for split, rows in selected.items():
        groups = defaultdict(Counter)
        path = output / f"{split}.jsonl"
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            for i, (lang, group, sample) in enumerate(rows, 1):
                results = [{"text": sample.content[a:b], "start": a, "end": b} for a, b in sample.spans]
                record = {
                    "id": f"{split}_{i:04d}", "lang": lang, "entity_type": group["type"],
                    "source": sample.source, "source_row": sample.row, "source_labels": sample.labels,
                    "content": sample.content, "prompt": group["prompt"], "result_list": results,
                }
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                groups[f"{lang}/{group['type']}"]["positive" if results else "negative"] += 1
        summary[split] = {
            "records": len(rows), "unique_texts": len({s.key for _, _, s in rows}),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "groups": groups,
        }
    manifest = {"seed": SEED, "max_seq_length": MAX_LENGTH, "splits": summary}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for split, stats in summary.items():
        print(f"{split}: {stats['records']} records, {stats['unique_texts']} unique texts")


# 解析参数并构建固定少样本数据集。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data" / "b2nerd_few_shot")
    args = parser.parse_args()
    config = json.loads((ROOT / "configs" / "few_shot_labels.json").read_text(encoding="utf-8"))
    review = json.loads((ROOT / "configs" / "reviewed_negative_rows.json").read_text(encoding="utf-8"))
    filters = json.loads((ROOT / "configs" / "positive_filters.json").read_text(encoding="utf-8"))
    write(args.output_dir, select(args.data, config, review, filters))


if __name__ == "__main__":
    main()
