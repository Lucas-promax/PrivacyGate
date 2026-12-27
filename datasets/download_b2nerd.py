#!/usr/bin/env python3
"""Fetch only the B2NERD paper's published 51,907 selected training rows."""

import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import requests

PROJECT = Path(__file__).resolve().parents[1]
DESTINATION = PROJECT / "datasets" / "B2NERD"
REVISION = "290e7f34c3b7e13962765e1f7a0c777695c28f03"
CONFIG_REVISION = "4cd1a5e8da233323b8b0fae191a31cd8a7d0e289"
URL = f"https://huggingface.co/datasets/Umean/B2NERD/resolve/{REVISION}/B2NERD_data.zip"
DIRECTORY_OFFSET = 462979458
ARCHIVE_SIZE = 463071860
# Bilingual training task list with the optional PileNER source excluded.
SOURCES = {
    "NER_en": (
        "ACE 2004", "ACE 2005", "AnatEM", "bc2gm", "bc4chemd", "bc5cdr",
        "Broad Tweet Corpus", "CoNLL 2003", "FabNER", "FindVehicle", "GENIA_NER",
        "HarveyNER", "MultiNERD", "ncbi", "Ontonotes", "PolyglotNER", "TweetNER7",
        "WikiANN en", "WikiNeural",
    ),
    "NER_zh": (
        "Boson", "bank", "CCKS2017", "CCKS2018", "CCKS2019", "CCKS2020",
        "chineseliterature-ner", "finance-sina", "gaiic2022", "imcs21", "MSRA",
        "multiconer22", "multiconer23", "nlpcc2018", "peopledaily2014", "ruijinmcc",
        "Taobao", "wanchuang", "Microbiota", "resume", "youku",
    ),
}
TOTALS = {"NER_en": 25403, "NER_zh": 26504}
MEMBERS = tuple(f"B2NERD/{group}/{name}/train.json" for group, names in SOURCES.items() for name in names)


# 请求远程文件中指定字节范围的数据。
def fetch_range(start, stop):
    data = bytearray()
    for _ in range(4):
        # 连接中断时从已收到的字节之后续传，保留本次区间的起点。
        offset = start + len(data)
        headers = {"Range": f"bytes={offset}-{stop - 1}", "Accept-Encoding": "identity"}
        expected = f"bytes {offset}-{stop - 1}/{ARCHIVE_SIZE}"
        try:
            with requests.get(URL, headers=headers, stream=True, timeout=(15, 20)) as response:
                if response.status_code != 206 or response.headers.get("Content-Range") != expected:
                    continue
                for chunk in response.iter_content(chunk_size=16384):
                    data.extend(chunk)
        except requests.RequestException:
            pass
        if len(data) == stop - start:
            return data
        if len(data) > stop - start:
            break
    raise OSError(f"Incomplete ZIP range {start}:{stop}")


# 下载包含指定训练数据的归档文件。
def fetch_selected_archive(path):
    # Store the central directory at its original offset, leaving unrelated entries sparse.
    with path.open("w+b") as stream:
        stream.seek(DIRECTORY_OFFSET)
        stream.write(fetch_range(DIRECTORY_OFFSET, ARCHIVE_SIZE))
        with ZipFile(stream) as archive:
            offsets = sorted(info.header_offset for info in archive.infolist())
            # 用下一条目起点确定当前条目的下载终点，包含文件头和压缩数据。
            next_offset = dict(pairwise([*offsets, DIRECTORY_OFFSET]))
            starts = [archive.getinfo(name).header_offset for name in MEMBERS]
        ranges = [(start, next_offset[start]) for start in starts]
        with ThreadPoolExecutor(max_workers=6) as pool:
            blocks = pool.map(lambda bounds: fetch_range(*bounds), ranges)
            for (start, _), data in zip(ranges, blocks):
                stream.seek(start)
                stream.write(data)


# 从归档中提取所需的 B2NERD 数据。
def extract(archive_path, stage):
    totals = dict.fromkeys(SOURCES, 0)
    files = {}
    with ZipFile(archive_path) as archive:
        for member in MEMBERS:
            data = archive.read(member)  # ZipFile checks the member CRC.
            relative = Path(member).relative_to("B2NERD")
            rows = json.loads(data)
            if not isinstance(rows, list):
                raise ValueError(f"Expected a JSON array in {relative}")
            totals[relative.parts[0]] += len(rows)
            destination = stage / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            files[relative.as_posix()] = {"samples": len(rows), "sha256": hashlib.sha256(data).hexdigest()}
    if totals != TOTALS:
        raise ValueError(f"Curated counts do not match the publication: {totals}")
    return {
        "repository": "Umean/B2NERD", "archive_revision": REVISION,
        "training_config_revision": CONFIG_REVISION, "split": "curated_train",
        "totals": totals, "files": files,
    }


# 检查本地数据是否与清单一致。
def matches_manifest(target, manifest):
    existing = {path.relative_to(target).as_posix(): path for path in target.rglob("*.json")}
    files = manifest["files"]
    return existing.keys() == files.keys() and all(
        hashlib.sha256(path.read_bytes()).hexdigest() == files[name]["sha256"]
        for name, path in existing.items()
    )


# 检查现有数据并下载、校验所需训练数据。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Use a local copy of the release ZIP")
    args = parser.parse_args()
    cache = PROJECT / ".cache" / "b2nerd"
    cache.mkdir(parents=True, exist_ok=True)
    DESTINATION.mkdir(parents=True, exist_ok=True)
    target = DESTINATION / "train"
    manifest_path = DESTINATION / "manifest.json"
    if args.archive is None and manifest_path.is_file():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            existing.get("archive_revision") == REVISION and existing.get("totals") == TOTALS
            and existing["files"].keys() == {Path(name).relative_to("B2NERD").as_posix() for name in MEMBERS}
            and matches_manifest(target, existing)
        ):
            print(f"Verified {sum(TOTALS.values()):,} existing curated training samples in {target}")
            return
    with TemporaryDirectory(dir=cache) as temp:
        stage = Path(temp) / "train"
        archive = args.archive
        if archive is None:
            archive = Path(temp) / "selected.zip"
            fetch_selected_archive(archive)
        manifest = extract(archive, stage)
        if target.exists():
            if not matches_manifest(target, manifest):
                raise FileExistsError(f"Existing training data differs from the selected archive: {target}")
        else:
            stage.rename(target)
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    print(f"Saved and verified {sum(TOTALS.values()):,} curated training samples in {target}")


if __name__ == "__main__":
    main()
