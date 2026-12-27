"""Read-only local Gate 1 scans. Reports never include matched text."""
from dataclasses import dataclass, field
import os
from pathlib import Path

from .gate1_rules import RuleDetector, TextExtractor

EXCLUDED = {".git", ".hg", ".svn", "__pycache__", ".venv", "node_modules", "conda_envs", ".cache"}
MAX_ROWS = 5000


@dataclass
class ScanReport:
    scanned: int = 0
    affected: int = 0
    matches: int = 0
    skipped: int = 0
    cancelled: bool = False
    rows: list = field(default_factory=list)
    issues: list = field(default_factory=list)

    # 统计指定原因导致的跳过文件。
    def skip(self, name, reason):
        self.skipped += 1
        if len(self.issues) < MAX_ROWS:
            self.issues.append((name, reason))


# 递归扫描本地文件，按文件类型、大小和编码过滤不可读内容。
# 返回命中位置、类型和跳过原因，支持进度回调和逐文件取消。
def scan_repository(target, *, cancelled=lambda: False, progress=None):
    root = Path(target).expanduser().absolute()
    if root.is_symlink() or not (root.is_dir() or root.is_file()):
        raise ValueError("请选择可读取的普通文件或目录，不支持符号链接。")
    report = ScanReport()
    detector = RuleDetector()
    extractor = TextExtractor()
    base = root if root.is_dir() else root.parent

    # 逐个返回待扫描文件，跳过排除目录和符号链接。
    def paths():
        if root.is_file():
            yield root
            return

        # 记录无法读取的目录，继续扫描其他路径。
        def failed(error):
            report.skip(error.filename, "无法访问目录")

        for folder, dirs, files in os.walk(root, onerror=failed):
            if cancelled():
                return
            dirs.sort()
            for name in dirs.copy():
                path = Path(folder) / name
                if name in EXCLUDED or path.is_symlink():
                    # 原地修改目录列表，让 os.walk 跳过整个子树。
                    dirs.remove(name)
                    report.skip(str(path.relative_to(base)), "排除目录或符号链接")
            for name in sorted(files):
                yield Path(folder) / name

    for path in paths():
        if cancelled():
            break
        name = str(path.relative_to(base))
        if progress:
            progress(report.scanned, report.matches, name)
        try:
            if path.is_symlink() or not path.is_file():
                report.skip(name, "符号链接或非普通文件")
                continue
            if path.stat().st_size > extractor.max_bytes:
                report.skip(name, "文件超过大小限制")
                continue
            try:
                hits = detector.scan_file(path, extractor)
            except UnicodeDecodeError:
                with path.open("rb") as stream:
                    prefix = stream.read(4)
                # UTF-8 解码失败时，按文件头识别 UTF-16，其余尝试 GB18030。
                encoding = "utf-16" if prefix.startswith((b"\xff\xfe", b"\xfe\xff")) else "gb18030"
                hits = detector.scan_file(path, TextExtractor(encoding=encoding))
        except UnicodeDecodeError:
            report.skip(name, "二进制或不支持的编码")
        except ValueError as error:
            report.skip(name, str(error))
        except OSError:
            report.skip(name, "文件无法读取")
        else:
            report.scanned += 1
            report.affected += bool(hits)
            report.matches += len(hits)
            # 只限制界面展示的明细条数，命中总数仍按全部结果统计。
            for hit in hits[:MAX_ROWS - len(report.rows)]:
                report.rows.append((name, hit.line, hit.column, hit.entity_type, hit.rule_id,
                                    "疑似" if hit.status == "suspected" else "命中"))
    report.cancelled = cancelled()
    return report
