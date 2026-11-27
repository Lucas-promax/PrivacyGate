# Gate2 UIE-M 微调

从本地 `models/uie-m-base` 初始化，使用 PaddleNLP 2.8.1 官方 Trainer。首轮使用 B2NERD 精选数据，覆盖 16 个「类别 × 语言」组合。中英文共有的人名、组织名、地名、产品名、作品名和疾病名之外，中文含品牌名和药物名，英文含事件名和汽车品牌名。[PaddleNLP 官方 UIE 示例](https://github.com/PaddlePaddle/PaddleNLP/tree/v2.8.1/applications/information_extraction/text)

| 集合 | 正例 | 负例 | 合计 |
| --- | ---: | ---: | ---: |
| 训练 | 80 | 48 | 128 |
| 验证 | 160 | 80 | 240 |
| 测试 | 320 | 160 | 480 |

一条记录是一组原文、提示词和字符区间标注。每个组合有 5 条训练正例和 3 条复核过的负例。三个集合按原文隔离，测试集用于参数确定后的独立比较。各组配额和文件校验和见 [数据清单](data/b2nerd_few_shot/manifest.json)。

## 文件位置

- [configs](configs) 存放标签范围、正例筛选规则和负例复核记录。
- [build_few_shot.py](build_few_shot.py) 按固定种子重建三个 JSONL。
- [prepare_b2nerd.py](prepare_b2nerd.py) 用于盘点上游标签或转换其他自定义映射。
- [train.py](train.py) 设置本地模型、WSL 库路径和低内存参数，再调用 [官方示例及本地适配](upstream)。
- `checkpoint/` 存放本轮权重、模型与分词器配置、训练指标。

## 训练方式

从项目根目录运行，沿用 `conda_envs/uie`：

```bash
conda_envs/uie/bin/python -B -m train.train_uie.build_few_shot
conda_envs/uie/bin/python -B -m train.train_uie.train \
  --train train/train_uie/data/b2nerd_few_shot/train.jsonl \
  --dev train/train_uie/data/b2nerd_few_shot/dev.jsonl \
  --output-dir train/train_uie/checkpoint
```

RTX 4060 8 GiB 配置冻结嵌入层及前 8 层，剩余约 2,894 万个参数可训练。训练和验证单批均为 1，梯度累积 8，序列长度 160，数据加载子进程 0，学习率 `5e-6`，训练 1 轮。共 16 次参数更新。

加 `--eval-only` 可只跑验证。用 `--model train/train_uie/checkpoint` 可载入微调权重。若要重跑一组新实验，另设输出目录。

## 首轮训练结果

2026-11-27 在 RTX 4060 完成 1 轮训练和 16 次参数更新。包含加载、验证和保存共耗时 **21.55 秒**。训练进程峰值 RSS 约 **3.35 GiB**，每秒采样的整卡显存峰值为 **3,541 MiB**。

| 同一份 240 条验证集 | Precision | Recall | F1 |
| --- | ---: | ---: | ---: |
| 原版 UIE-M | 75.44% | 43.43% | 55.13% |
| 5-shot 微调版 | 76.98% | 48.99% | 59.88% |

指标由官方 Trainer 按 token 区间计算。480 条测试集保留用于独立评测。训练权重保存在 [model_state.pdparams](checkpoint/model_state.pdparams)，训练及验证记录在 [trainer_state.json](checkpoint/trainer_state.json)。

## 三轮对照与检查点选择

使用相同的训练数据和参数，从原版 UIE-M 重新训练 3 轮。复用相同的 240 条验证集，每 16 次参数更新保存一个检查点。复现时使用上方训练命令，将输出改为新目录，并传入以下官方参数：

```bash
-- --num_train_epochs 3 --save_steps 16 --save_total_limit 3 --logging_steps 16
```

| 检查点 | 验证集 Precision | Recall | Micro F1 |
| --- | ---: | ---: | ---: |
| 原版 | 75.44% | 43.43% | 55.13% |
| 第 1 轮 | 76.98% | 48.99% | 59.88% |
| 第 2 轮 | 75.00% | 51.52% | 61.08% |
| 第 3 轮 | 75.35% | 54.04% | 62.94% |

在 16 个类型与语言组合中，先检查各组的正确命中数是否低于原版，再按验证集总体 F1 选择。选中的 [第 3 轮检查点](checkpoint/best) 保留了验证集各组的正确命中数，中文人名和英文组织名分别多了 2 个误报。训练总耗时 43.94 秒，整卡采样显存峰值为 3,788 MiB，进程峰值 RSS 约 3.58 GiB。

[选型记录](checkpoint/epoch_comparison/reports/selection.json) 和同目录的验证结果包含每个类别的计数。使用 [evaluate.py](evaluate.py) 可按类别复跑。它与 PaddleNLP Trainer 一样按 token 区间评分。

### 独立测试

锁定第 3 轮后，只在固定的 480 条 B2NERD 测试集上比较原版和选定权重。

| 模型 | 正确命中 | 误报 | Precision | Recall | Micro F1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 原版 | 155 | 71 | 68.58% | 39.24% | 49.92% |
| 第 3 轮 | 202 | 104 | 66.01% | 51.14% | 57.63% |

中文组织名命中从 0 增至 11，中文地名从 1 增至 6。中文人名多命中 1 个，同时多报 7 个。英文产品名少命中 1 个，多报 3 个。这里的保留检查覆盖 B2NERD 中选定的 16 组，原 Gate2 的证件号码、邮箱等能力还需要单独回归。

[原版测试 JSON](checkpoint/epoch_comparison/reports/test-base.json) · [第 3 轮测试 JSON](checkpoint/epoch_comparison/reports/test-selected.json)
