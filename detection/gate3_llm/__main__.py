"""Redact UTF-8 input from stdin with one or more policies."""

import argparse
import os
import sys

from . import AdversarialRedactor, OpenAIChatClient, RedactionError


# 从标准输入读取文本，按指定隐私规则执行改写并输出结果。
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", action="append", required=True, help="Policy text. Repeat for multiple policies.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", default="qwen3-4b-instruct-2507")
    parser.add_argument("--iterations", type=int, default=1)
    args = parser.parse_args()
    try:
        client = OpenAIChatClient(
            base_url=args.base_url, model=args.model, api_key=os.environ.get("PRIVACYGATE_GATE3_API_KEY"),
        )
        text = AdversarialRedactor(client).redact(sys.stdin.read(), args.policy, iterations=args.iterations)
    except (ValueError, RedactionError) as error:
        parser.exit(1, f"{error}\n")
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
