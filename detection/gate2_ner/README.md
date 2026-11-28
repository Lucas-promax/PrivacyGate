# Gate2 PII 实体检测

Gate2 使用本地 UIE-M 抽取姓名、手机号、身份证号、地址、邮箱、银行卡号、护照号码和车牌号码。检测结果包含实体类型、原文字符偏移 `[start, end)` 和模型置信分。

在项目根目录用 `conda_envs/uie` 环境运行。模型使用 `models/uie-m-base/` 下的权重，可用 `models/scripts/uie/download_uie-m-base.py` 准备。

```python
from detection.gate2_ner import NERDetector, UIEModel

detector = NERDetector(UIEModel(device="auto"))
findings = detector.detect("联系人张三，邮箱 zhangsan@example.com。")
```

同一个检测器可重复调用，也可以用 `detect_batch(texts)` 批量处理，结果按输入顺序返回。

单次调用可通过 `extra_prompt_types` 增加检测项，键是传给 UIE 的提示词，值是返回的实体类型。默认检测项仍会参与本次检测。若传入已有提示词，则本次调用使用传入的实体类型。下一次调用可使用另一组提示词或恢复默认检测项。

```python
findings = detector.detect(
    "患者张三在北京大学就诊，诊断为肺炎。",
    extra_prompt_types={"就诊机构": "medical_institution", "诊断": "diagnosis"},
)
```

`detect_batch(texts, extra_prompt_types=...)` 对批内所有文本使用同一组提示词。

## 代码结构

- `uie.py` 加载本地模型、设置设备和调用 Taskflow。
- `entities.py` 将提示词映射为实体类型，执行置信分过滤和区间校验。
- `detector.py` 负责重叠分段、批量调用、全文偏移回填和去重。
- `models.py` 定义候选、检测结果及可替换的 `EntityModel` 接口。

## 测试与评测

- `tests/unit/` 存放单元测试。
- `tests/benchmarks/` 存放数据集评测入口和共用的评分逻辑。
- `tests/results/` 按数据集存放实验结果，包含逐条预测 JSON。

在项目根目录运行单元测试：

```bash
conda_envs/uie/bin/python -B -m unittest discover -s detection/gate2_ner/tests/unit
```

运行普通文本集全量评测。以下库路径适用于项目目前的 WSL GPU 环境：

```bash
LD_LIBRARY_PATH="$PWD/conda_envs/uie/lib:/usr/lib/wsl/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
  conda_envs/uie/bin/python -B -m detection.gate2_ner.tests.benchmarks.evaluate_pii_bench_zh --device gpu:0
```

评测读取 `datasets/pii-bench-zh/data/`，可以运行 `datasets/download_pii_bench_zh.py` 准备数据。加 `--limit 30` 可用固定种子抽样。聊天集需显式指定 `--split chat`，两个集合一起运行用 `--split all`。评测按实体类型、起点和终点精确匹配，输出各类别和 micro Precision、Recall、F1。

如需保存逐条预测，在评测命令后加 `--limit 100 --seed 42 --output /tmp/pii_bench_zh_sample_100.json`。JSON 包含样本 ID、预测实体及置信分、真值实体和汇总指标，`exact_match` 表示实体类型与区间均匹配。历史抽样结果见 [中文 schema](tests/results/pii_bench_zh/pii_bench_zh_sample_100_zh.json) 和 [英文 schema](tests/results/pii_bench_zh/pii_bench_zh_sample_100_en.json)。

### PrivacyNER-Bench

在相同的 GPU 环境下运行：

```bash
LD_LIBRARY_PATH="$PWD/conda_envs/uie/lib:/usr/lib/wsl/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
  conda_envs/uie/bin/python -B -m detection.gate2_ner.tests.benchmarks.evaluate_privacyner_bench --device gpu:0
```

评测读取全部 306 条样本。按样本语言从词库选用每个类别的首个提示词，模型只运行该语言对应的五项 schema。结果包含总体及各语言指标、实际使用的提示词和逐条预测，默认写到 [language_matched.json](tests/results/privacyner_bench/language_matched.json)。

