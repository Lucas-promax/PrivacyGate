# 定义模型可用的工具，并管理工作区内的文件读写和目录操作。
import json
import shutil
from pathlib import Path

LIMIT = 64 * 1024

SCHEMAS = [
    {"type": "function", "function": {"name": name, "description": description,
        "parameters": {"type": "object", "properties": props, "required": required,
                       "additionalProperties": False}}}
    for name, description, props, required in [
        ("shell", "执行受限只读命令；仅 pwd/ls/cat/head/tail/wc/rg 和只读 Git 查询，禁止组合、重定向、解释器。", {"command": {"type": "string"}}, ["command"]),
        ("list_directory", "列出工作区内目录的直接子项。", {"path": {"type": "string"}}, ["path"]),
        ("create_directory", "在工作区内创建目录（包括父目录）。", {"path": {"type": "string"}}, ["path"]),
        ("delete_path", "删除工作区内文件或递归删除目录；不可删除工作区根目录。", {"path": {"type": "string"}}, ["path"]),
        ("move_path", "移动或重命名工作区内文件、目录，目标必须不存在。", {"source": {"type": "string"}, "destination": {"type": "string"}}, ["source", "destination"]),
        ("copy_path", "复制工作区内文件或目录，目标必须不存在，目录内符号链接原样复制。", {"source": {"type": "string"}, "destination": {"type": "string"}}, ["source", "destination"]),
        ("read_file", "读取工作区内 UTF-8 文本文件，最多 64 KiB。", {"path": {"type": "string"}}, ["path"]),
        ("write_file", "创建或覆盖工作区内 UTF-8 文件。", {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
        ("replace_text", "精确替换文件中唯一出现的 old 文本；不匹配或多次匹配时失败。", {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}, ["path", "old", "new"]),
    ]
]


class Workspace:
    def __init__(self, root):
        """接收工作区路径，解析真实目录并保存，路径无效时抛出异常。"""
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("工作区必须是目录")

    def path(self, value):
        """接收文件路径，返回工作区内的真实路径，越界路径会被拒绝。"""
        path = (self.root / value).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("路径超出工作区")
        return path

    def entry(self, value):
        """管理目录项时不跟随末尾符号链接，避免误删链接指向的目标。"""
        raw = self.root / value
        if raw.name == "..":
            raise ValueError("目录管理路径不能以 .. 结尾")
        path = raw.parent.resolve() / raw.name
        if not path.is_relative_to(self.root) or path == self.root:
            raise ValueError("不能操作工作区外的路径或工作区根目录")
        return path

    def manage(self, name, args):
        """创建、删除、复制或移动工作区内目录项。"""
        if name == "create_directory":
            target = self.path(args["path"])
            target.mkdir(parents=True, exist_ok=True)
        elif name == "delete_path":
            target = self.entry(args["path"])
            if target.is_symlink() or not target.is_dir():
                target.unlink()
            else:
                shutil.rmtree(target)
        else:
            source = self.entry(args["source"])
            target = self.entry(args["destination"])
            # 失效的符号链接也占用目标路径，不能直接覆盖。
            if target.exists() or target.is_symlink():
                raise ValueError("目标已存在，请先删除或选择新路径")
            if target.is_relative_to(source):
                raise ValueError("不能复制或移动到自身或子目录")
            if name == "copy_path":
                # 顶层文件链接必须指向工作区内；目录内链接原样复制，不访问目标。
                source = self.path(args["source"])
                if not source.is_file() and not source.is_dir():
                    raise ValueError("源必须是普通文件或目录")
                if target.is_relative_to(source):
                    raise ValueError("不能复制到源目录内")
                target.parent.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    shutil.copytree(source, target, symlinks=True, copy_function=shutil.copyfile)
                else:
                    shutil.copyfile(source, target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                source.rename(target)
        return json.dumps({"operation": name, "path": str(target.relative_to(self.root))}, ensure_ascii=False)

    def read(self, path):
        """接收文件路径，返回最多 64 KiB 的 UTF-8 文本，读取失败时抛出异常。"""
        target = self.path(path)
        if not target.is_file() or target.stat().st_size > LIMIT:
            raise ValueError("文件不存在、不是普通文件或超过 64 KiB")
        return target.read_text(encoding="utf-8")

    def execute(self, name, args):
        """接收工具名及参数字典，执行受限操作并返回文本结果。"""
        if name in {"create_directory", "delete_path", "copy_path", "move_path"}:
            return self.manage(name, args)
        if name == "shell":
            from .shell import execute
            return execute(args["command"], self)
        if name == "list_directory":
            target = self.path(args["path"])
            entries = sorted(target.iterdir(), key=lambda p: p.name)
            return "\n".join(p.name + ("/" if p.is_dir() else "") for p in entries[:500])
        if name == "read_file":
            return self.read(args["path"])
        if name not in {"write_file", "replace_text"}:
            raise ValueError("未知工具")
        target = self.path(args["path"])
        if target.exists() and not target.is_file():
            raise ValueError("目标必须是普通文件")
        # 多个路径可能指向同一文件，写入会同时修改其他路径下的内容。
        if target.exists() and target.stat().st_nlink > 1:
            raise ValueError("禁止修改硬链接文件")
        if name == "replace_text":
            content = self.read(args["path"])
            old = args["old"]
            # 要求原文唯一，避免模型给出的片段同时匹配多处。
            if not old or content.count(old) != 1:
                raise ValueError("old 必须非空且精确出现一次")
            content = content.replace(old, args["new"], 1)
        else:
            content = args["content"]
        if len(content.encode("utf-8")) > LIMIT:
            raise ValueError("写入内容超过 64 KiB")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return json.dumps({"written": str(target.relative_to(self.root))}, ensure_ascii=False)
