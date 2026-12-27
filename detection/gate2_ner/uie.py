"""Local UIE-M backend. Load Paddle only when constructing the backend."""

import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal, Sequence

from .entities import PROMPT_TYPES
from .models import Candidate

PROJECT = Path(__file__).resolve().parents[2]
UIEModelName = Literal["base", "finetuned"]
MODEL_CHECKPOINTS = {
    "base": PROJECT / "models" / "uie-m-base",
    "finetuned": PROJECT / "train" / "train_uie" / "checkpoint" / "best",
}
_MODEL_FILES = (
    "model_state.pdparams", "config.json", "model_config.json", "sentencepiece.bpe.model",
    "vocab.txt", "tokenizer_config.json", "special_tokens_map.json",
)


class UIEModel:
    """Load `model="base"` (the default), `model="finetuned"`, or `checkpoint=path`.

    Reuse this instance across detection calls to keep its predictor loaded.
    """

    # 加载指定设备上的本地 UIE 模型和分词器。
    def __init__(
        self, *, device: str = "auto", batch_size: int = 1,
        model: UIEModelName | None = None,
        checkpoint: str | Path | None = None,
    ):
        if device not in {"auto", "cpu", "gpu:0"}:
            raise ValueError("device must be auto, cpu or gpu:0")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if model is not None and checkpoint is not None:
            raise ValueError("Specify either a model name or a custom checkpoint")
        if model is not None and model not in MODEL_CHECKPOINTS:
            raise ValueError(f"Unknown UIE-M model: {model!r}; choose base or finetuned")
        path = Path(checkpoint) if checkpoint is not None else MODEL_CHECKPOINTS[model or "base"]
        if not (path / "model_state.pdparams").is_file():
            raise FileNotFoundError(f"Local UIE-M weights are missing in {path}")
        self.checkpoint = path.resolve()
        os.environ.setdefault("PPNLP_HOME", str(PROJECT / ".cache" / "paddlenlp"))
        from paddlenlp import Taskflow
        from models.scripts.uie.uie_device import select_device

        self.device = select_device(device)
        self._lock = Lock()
        self._workspace = None
        task_path = self.checkpoint
        if self.checkpoint != MODEL_CHECKPOINTS["base"].resolve():
            cache = PROJECT / ".cache"
            cache.mkdir(exist_ok=True)
            # Taskflow exports its static model next to the input weights.
            self._workspace = TemporaryDirectory(dir=cache, prefix="gate2-uie-")
            task_path = Path(self._workspace.name)
        try:
            if self._workspace is not None:
                for name in _MODEL_FILES:
                    source = self.checkpoint / name
                    if source.is_file():
                        shutil.copyfile(source, task_path / name)
            self._extract = Taskflow(
                "information_extraction",
                model="uie-m-base",
                task_path=str(task_path),
                schema=list(PROMPT_TYPES),
                device_id=0 if self.device == "gpu:0" else -1,
                batch_size=batch_size,
                # With one example per batch, pad only to the next token bucket.
                dynamic_max_length=[64, 128, 256, 384, 512] if batch_size == 1 else None,
                split_sentence=False,
            )
        except Exception:
            if self._workspace is not None:
                self._workspace.cleanup()
            raise

    # 对输入文本和抽取提示执行模型推理，返回实体候选。
    def predict(
        self, texts: Sequence[str], *, prompts: Sequence[str] | None = None
    ) -> list[list[Candidate]]:
        if not texts:
            return []
        # 抽取提示是共享模型的状态，切换、推理和恢复默认提示必须一起加锁。
        with self._lock:
            try:
                if prompts is not None:
                    self._extract.set_schema(list(prompts))
                results = self._extract(list(texts))
            finally:
                if prompts is not None:
                    self._extract.set_schema(list(PROMPT_TYPES))
        return [
            [
                Candidate(prompt, span["start"], span["end"], span["text"], float(span["probability"]))
                for prompt, spans in result.items()
                for span in spans
                if "start" in span and "end" in span
            ]
            for result in results
        ]
