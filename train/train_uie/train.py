"""Launch the PaddleNLP 2.8.1 UIE-M fine-tuning example with local paths."""

import argparse
import os
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
UPSTREAM = Path(__file__).resolve().parent / "upstream" / "finetune.py"


# 解析训练参数，设置本地模型及数据路径并启动 UIE 微调程序。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, required=True, help="Training UIE JSONL")
    parser.add_argument("--dev", type=Path, required=True, help="Validation UIE JSONL")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=PROJECT / "models" / "uie-m-base")
    parser.add_argument("--device", choices=("cpu", "gpu"), default="gpu")
    parser.add_argument("--freeze-encoder-layers", type=int, default=8, help="Freeze the embeddings and this many lower encoder layers; 0 disables freezing")
    parser.add_argument("--eval-only", action="store_true", help="Run validation without updating weights")
    args, extra = parser.parse_known_args()
    # 分隔符后的参数直接传给上游训练脚本。
    if extra and extra[0] == "--":
        extra = extra[1:]
    elif extra:
        parser.error("Put additional PaddleNLP options after --")
    if args.freeze_encoder_layers < 0:
        parser.error("--freeze-encoder-layers must be nonnegative")
    for path in (args.train, args.dev, args.model / "model_state.pdparams"):
        if not path.is_file():
            parser.error(f"Missing input: {path}")
    config = args.model / "config.json"
    if not config.is_file():
        parser.error(f"Missing UIE-M checkpoint configuration: {config}")

    env = os.environ.copy()
    env.setdefault("PPNLP_HOME", str(PROJECT / ".cache" / "paddlenlp"))
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if args.device == "gpu":
        library_paths = [Path(sys.prefix) / "lib", Path("/usr/lib/wsl/lib")]
        env["LD_LIBRARY_PATH"] = os.pathsep.join([
            *(str(path) for path in library_paths if path.is_dir()),
            *filter(None, env.get("LD_LIBRARY_PATH", "").split(os.pathsep)),
        ])

    cmd = [
        sys.executable, "-B", str(UPSTREAM),
        "--model_name_or_path", str(args.model.resolve()), "--multilingual", "true",
        "--train_path", str(args.train.resolve()), "--dev_path", str(args.dev.resolve()),
        "--output_dir", str(args.output_dir.resolve()), "--device", args.device,
        "--do_train", str(not args.eval_only).lower(), "--do_eval", "true",
        "--per_device_train_batch_size", "1", "--per_device_eval_batch_size", "1",
        "--gradient_accumulation_steps", "8", "--max_seq_length", "160",
        "--dataloader_num_workers", "0", "--eval_accumulation_steps", "8",
        "--evaluation_strategy", "epoch", "--save_total_limit", "1",
        "--freeze_encoder_layers", str(args.freeze_encoder_layers),
        "--learning_rate", "5e-6", "--num_train_epochs", "1", "--seed", "42",
        "--report_to", "none", *extra,
    ]
    os.execve(sys.executable, cmd, env)


if __name__ == "__main__":
    main()
