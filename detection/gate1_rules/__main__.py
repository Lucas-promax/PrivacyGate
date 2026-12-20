"""JSON CLI；规则清单、规则选择及显式失败报告。"""
import argparse
import json
import sys

from . import RuleDetector, TextExtractor
from .catalog import ALL_RULES


# 解析规则选择及输入参数，执行检测并以 JSON 格式输出结果。
def main():
    parser = argparse.ArgumentParser(description='本地凭证及结构化 PII 扫描')
    parser.add_argument('files', nargs='*')
    parser.add_argument('--encoding', default='utf-8-sig')
    parser.add_argument('--max-bytes', type=int, default=10 * 1024 * 1024)
    parser.add_argument('--list-rules', action='store_true', help='输出全部规则清单，不扫描文件')
    parser.add_argument('--rule', action='append', help='仅启用指定规则 ID，可重复')
    parser.add_argument('--no-entropy', action='store_true', help='关闭高熵候选')
    parser.add_argument('--include-network', action='store_true', help='启用公网 IPv4 候选')
    parser.add_argument('--include-placeholders', action='store_true', help='保留明确占位符候选')
    args = parser.parse_args()
    if args.list_rules:
        print(json.dumps([{
            'rule_id': r.id, 'category': r.category, 'entity_type': r.entity_type,
            'status': r.status, 'confidence': r.confidence, 'validator': r.validator,
            'pattern': r.pattern, 'flags': r.flags,
        } for r in ALL_RULES], ensure_ascii=False, indent=2))
        return 0
    if not args.files:
        parser.error('请提供文件，或使用 --list-rules')
    rules = None
    if args.rule:
        ids = set(args.rule)
        unknown = ids - {r.id for r in ALL_RULES}
        if unknown:
            parser.error('未知规则: ' + ', '.join(sorted(unknown)))
        if args.no_entropy and any(id.endswith('_entropy') for id in ids):
            parser.error('--no-entropy 与显式熵规则冲突')
        rules = tuple(r for r in ALL_RULES if r.id in ids)
    try:
        extractor = TextExtractor(args.encoding, args.max_bytes)
        detector = RuleDetector(rules, include_entropy=not args.no_entropy,
                                include_network=args.include_network,
                                filter_placeholders=not args.include_placeholders)
    except ValueError as exc:
        parser.error(str(exc))
    results, errors = [], []
    for path in args.files:
        try:
            results.extend(f.to_dict() for f in detector.scan_file(path, extractor))
        except (OSError, UnicodeError, ValueError, LookupError) as exc:
            # 不回显异常中的原始字节；失败文件不记作“无命中”。
            errors.append({'file': path, 'error': type(exc).__name__})
    print(json.dumps({'findings': results, 'errors': errors}, ensure_ascii=False, indent=2))
    return 2 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
