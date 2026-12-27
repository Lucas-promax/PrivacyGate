"""Generate the benchmark and reusable LLM batches using only the standard library."""

import argparse
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

from templates.scenarios import CONTRASTS, MULTI, NEGATIVES, SINGLE

ROOT = Path(__file__).resolve().parent
SLOT = re.compile(r"\{([0-9]+)\}")
MARKER = re.compile(r"<E([0-9]+)>(.*?)</E\1>", re.DOTALL)
STRAY_MARKER = re.compile(r"</?E[0-9]+")
TYPES = ("person", "organization", "location", "project", "product")


# 将记录逐行写入 JSONL 文件。
def write_jsonl(path, rows):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


# 读取用于构造隐私测试样本的实体数据。
def load_entries():
    catalog = json.loads((ROOT / "entities.json").read_text(encoding="utf-8"))
    if set(catalog["types"]) != set(TYPES):
        raise ValueError("Unexpected benchmark entity types")
    entries = defaultdict(list)
    keys = set()
    for kind, spec in catalog["types"].items():
        for entry in spec["entries"]:
            key = (kind, entry["lang"], entry["text"])
            if key in keys or not entry["text"].strip():
                raise ValueError(f"Invalid or repeated entity entry: {key}")
            keys.add(key)
            entries[kind, entry["lang"]].append({"type": kind, **entry})
    return entries


# 根据场景模板和实体数据构造测试案例。
def make_cases(entries, seed):
    rng = random.Random(seed)
    # 对照样本沿用同一词面，在不同语境中分别标注和留空。
    contrast_literals = {
        (lang, group): entity[1]
        for lang, group, entity, _ in CONTRASTS
        if entity is not None
    }
    cases = []
    counters = Counter()

    # 为当前语言生成连续样本编号并登记场景。
    def add(lang, scenario, template_id, template, entities=(), contrast=None, literals=()):
        counters[lang] += 1
        cases.append({
            "id": f"privacyner_{lang}_{counters[lang]:04d}",
            "lang": lang,
            "scenario": scenario,
            "template_id": template_id,
            "template": template,
            "entities": list(entities),
            "contrast_id": contrast,
            "unlabelled_literals": list(literals),
        })

    for lang in ("zh", "en"):
        for kind in TYPES:
            for entry in entries[kind, lang]:
                group = entry.get("subtype", kind)
                templates = SINGLE[lang][group]
                index = rng.randrange(len(templates))
                add(lang, "single_entity", f"single_{group}_{index}", templates[index], [entry])

        for index, (selectors, template) in enumerate(MULTI[lang]):
            selected = []
            for selector in selectors:
                kind, _, subtype = selector.partition(".")
                pool = [
                    entry for entry in entries[kind, lang]
                    if entry["origin"] == "synthetic" and (not subtype or entry.get("subtype") == subtype)
                ]
                selected.append(rng.sample(pool, 5))
            for entities in zip(*selected):
                add(lang, "multi_entity", f"multi_{index}", template, entities)

        for contrast_lang, group, entity, template in CONTRASTS:
            if lang != contrast_lang:
                continue
            if entity is None:
                add(lang, "ambiguity", f"contrast_{group}", template, contrast=group,
                    literals=[contrast_literals[lang, group]])
            else:
                kind, value = entity
                entry = next(entry for entry in entries[kind, lang] if entry["text"] == value)
                add(lang, "ambiguity", f"contrast_{group}", template, [entry], contrast=group)

        for index, text in enumerate(NEGATIVES[lang]):
            add(lang, "no_entity", f"negative_{index}", text)
    return cases


# 将场景模板渲染为带实体标记的文本。
def render_marked(case):
    entries = case["entities"]

    # 将模板槽位替换为带编号标记的实体原文。
    def replace_slot(match):
        index = int(match[1])
        return f"<E{index}>{entries[index]['text']}</E{index}>"

    return SLOT.sub(replace_slot, case["template"])


# 从带标记的文本中提取实体，去掉标记后计算字符区间。
# 检查实体是否缺失、重复或被改写，并保留对照样本中的未标注词。
def to_sample(case, marked, source):
    chunks = []
    outside = []
    labels = []
    # cursor 跟踪带标签的原文，char_offset 跟踪去掉标签后的字符位置。
    cursor = char_offset = 0
    used = set()
    entries = case["entities"]
    for match in MARKER.finditer(marked):
        prefix = marked[cursor:match.start()]
        index, surface = int(match[1]), match[2]
        if STRAY_MARKER.search(prefix) or index in used or index >= len(entries):
            raise ValueError(f"Invalid entity marker in {case['id']}")
        entry = entries[index]
        if surface != entry["text"]:
            raise ValueError(f"Entity surface changed in {case['id']}")
        used.add(index)
        start = char_offset + len(prefix)
        char_offset = start + len(surface)
        chunks.extend((prefix, surface))
        outside.append(prefix)
        cursor = match.end()
        label = {
            "type": entry["type"], "text": surface, "start": start, "end": char_offset,
            "entity_id": entry["entity_id"], "origin": entry["origin"],
        }
        if "subtype" in entry:
            label["subtype"] = entry["subtype"]
        labels.append(label)

    tail = marked[cursor:]
    if len(used) != len(entries) or STRAY_MARKER.search(tail):
        raise ValueError(f"Missing or invalid entity markers in {case['id']}")
    chunks.append(tail)
    outside.append(tail)
    text = "".join(chunks)
    if not text.strip() or SLOT.search(text):
        raise ValueError(f"Empty sample or unresolved template slot in {case['id']}")
    for literal in case["unlabelled_literals"]:
        if not any(literal in part for part in outside):
            raise ValueError(f"Missing unlabelled literal in {case['id']}")
    for label in labels:
        if text[label["start"]:label["end"]] != label["text"]:
            raise ValueError(f"Invalid offsets in {case['id']}")
        # 同一实体在标记外重复出现会造成漏标，拒绝这类样本。
        if any(label["text"] in part for part in outside):
            raise ValueError(f"Entity surface repeated outside its marker in {case['id']}")
    sample = {
        "id": case["id"], "lang": case["lang"], "text": text, "entities": labels,
        "scenario": case["scenario"], "template_id": case["template_id"], "source": source,
    }
    if case["contrast_id"] is not None:
        sample["contrast_id"] = case["contrast_id"]
    return sample


# 将案例整理成可复用的模型提示词批次。
def prompt_batches(cases, batch_size):
    template = (ROOT / "prompt_template.txt").read_text(encoding="utf-8")
    for start in range(0, len(cases), batch_size):
        batch = cases[start:start + batch_size]
        payload = [{
            "id": case["id"],
            "language": case["lang"],
            "scenario": case["scenario"],
            "reference_context": case["template"],
            "unlabelled_literals": case["unlabelled_literals"],
            "required_entities": [
                {**entry, "marker": f"E{i}"} for i, entry in enumerate(case["entities"])
            ],
        } for case in batch]
        prompt = template.replace("{cases_json}", json.dumps(payload, ensure_ascii=False, indent=2))
        yield {"batch_id": f"batch_{start // batch_size + 1:03d}", "prompt": prompt}


# 从文件读取模型生成的响应数据。
def load_responses(path, cases):
    responses = json.loads(path.read_text(encoding="utf-8"))
    by_id = {}
    for item in responses:
        if not isinstance(item, dict) or set(item) != {"id", "marked_text"} or not all(
            isinstance(value, str) for value in item.values()
        ):
            raise ValueError("Each response requires exactly two string fields: id and marked_text")
        case_id = item["id"]
        if case_id in by_id:
            raise ValueError(f"Duplicate response ID: {case_id}")
        by_id[case_id] = item["marked_text"]
    if by_id.keys() != {case["id"] for case in cases}:
        raise ValueError("Response IDs must match the full generation plan")
    return by_id


# 解析生成参数并写出测试数据和提示词批次。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--batch-size", type=int, default=12)
    parser.add_argument("--responses", type=Path, help="Import a combined JSON array of LLM responses.")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    cases = make_cases(load_entries(), args.seed)
    if args.responses is None:
        samples = [to_sample(case, render_marked(case), "template") for case in cases]
    else:
        responses = load_responses(args.responses, cases)
        samples = [to_sample(case, responses[case["id"]], "llm") for case in cases]
    if len({sample["text"] for sample in samples}) != len(samples):
        raise ValueError("Duplicate sample text")
    output = args.output_dir or ROOT / ("data" if args.responses is None else "data-llm")
    output.mkdir(parents=True, exist_ok=True)
    write_jsonl(output / "privacyner_bench.jsonl", samples)
    write_jsonl(output / "prompt_batches.jsonl", prompt_batches(cases, args.batch_size))
    by_language = Counter(sample["lang"] for sample in samples)
    by_type = Counter(entity["type"] for sample in samples for entity in sample["entities"])
    print(f"Samples: {dict(sorted(by_language.items()))}; entities: {dict(sorted(by_type.items()))}")
    print(f"Saved dataset and prompt batches to {output}")


if __name__ == "__main__":
    main()
