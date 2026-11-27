# PrivacyNER-Bench

PrivacyNER-Bench 是用于 PrivacyGate Gate2 的中英文命名实体识别数据集。首版共 **306 条文本、398 个标注区间**，包括中文 152 条、英文 154 条。语料由本地模板生成，场景为虚构或中性示例，也包含公开人物、组织、地名和产品词条。

| 样本场景 | 中文 | 英文 |
| --- | ---: | ---: |
| 单实体 | 104 | 104 |
| 多实体 | 30 | 30 |
| 歧义对照 | 8 | 10 |
| 普通无实体 | 10 | 10 |

歧义对照中也有 8 条无实体样本，合计有 28 条无实体样本。标注类别是 `person`、`organization`、`location`、`project`、`product`，对应 81、82、80、83、72 个标注区间。

## 文件

- [privacyner_bench.jsonl](data/privacyner_bench.jsonl) 是已生成的数据集，每行一个 JSON 样本。
- [entities.json](entities.json) 是可编辑的双语种子词库，词条记录类型、词面、语言、来源及实体 ID。各类的 `prompts` 可用于测试模型提示词，同一类别的真值继续使用稳定的类型 ID。
- [prompt_template.txt](prompt_template.txt) 约束语言、实体用法、输出格式和标注边界。
- [prompt_batches.jsonl](data/prompt_batches.jsonl) 是填好生成任务的 26 批提示词，每行含 `batch_id` 和可直接提交给模型的 `prompt`。
- [generate.py](generate.py) 负责生成数据、导出提示词、导入模型响应和校验偏移。[scenarios.py](templates/scenarios.py) 保存本地句式及歧义对照。

## 标注口径

每条样本含 `id`、`lang`、`text`、`entities`、`scenario`、`template_id` 和 `source`。一个标注含 `type`、`text`、`start`、`end`、`entity_id` 和 `origin`，部分类型还有 `subtype`。字符偏移采用 Python 字符串的半开区间，满足 `sample["text"][start:end] == entity["text"]`。无实体样本使用空数组。

- 实体类型由上下文决定。带同一 `contrast_id` 的样本展示同一词面的不同用法，例如 `Jordan` 可标为人名或地名，`Apple` 作水果时留空。
- 地理位置区分 `place` 和 `address`，完整地址标为一个区间。项目区分 `formal_name` 和 `codename`，普通描述留空。
- 使用扁平标注。完整产品名称内部的品牌词不重复标注，引号和头衔通常排除在区间外。
- 标签用于实体识别。是否脱敏由使用场景和策略决定。

## 生成与复现

从仓库根目录用 Python 3 运行，无需模型、网络或第三方依赖：

```bash
python3 -B datasets/PrivacyNER-Bench/generate.py --seed 42 --batch-size 12
```

该命令重建 `data/` 中的基线语料和批量提示词。要尝试多样化改写，把提示词文件每行的 `prompt` 交给生成模型，将各批返回的 JSON 数组合并成一个数组，再导入：

```bash
python3 -B datasets/PrivacyNER-Bench/generate.py --seed 42 --responses /path/to/responses.json
```

默认写到 `data-llm/`，可用 `--output-dir` 改变位置。导入器按样本 ID 校验响应，用 `<E0>…</E0>` 等标记计算字符偏移。模型新增了哪些未标注实体、是否写出了要求的语境，仍需人工抽检。本次发布的 JSONL 使用本地模板，未调用外部模型。

首版适合做开发回归和提示词对比。固定句式与词条会复用，暂未划分训练集和测试集，也未覆盖手机号、证件号等结构化 PII。以后如需建立独立测试集，应同时隔离重复实体及其别名、模板家族和歧义对照组。
