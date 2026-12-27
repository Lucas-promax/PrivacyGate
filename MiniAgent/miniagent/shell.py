"""Shell 命令的应用层权限检查，不提供操作系统沙箱隔离。"""
# 限制 Shell 命令的类型、参数和工作目录，并执行通过检查的命令。
import os
import shlex
import subprocess
import tempfile
from pathlib import Path

# 仅允许下列程序名，使用参数列表启动程序。
ALLOWED = {"pwd", "ls", "cat", "head", "tail", "wc", "rg", "git"}
GIT_ACTIONS = {"status", "diff", "log", "show", "ls-files"}
DENIED = {
    "rm", "rmdir", "unlink", "shred", "mv", "cp", "install", "touch", "mkdir",
    "truncate", "tee", "dd", "mkfs", "fdisk", "parted", "mount", "umount",
    "chmod", "chown", "chgrp", "sudo", "su", "doas", "kill", "pkill", "killall",
    "shutdown", "reboot", "poweroff", "systemctl", "service", "crontab",
    "bash", "sh", "zsh", "fish", "eval", "exec", "env", "xargs", "find",
    "python", "python3", "perl", "ruby", "node", "php", "lua", "awk", "sed",
    "curl", "wget", "ssh", "scp", "rsync", "pip", "conda", "npm", "make",
}


def validate(command, workspace):
    """接收命令文本和工作区，校验权限并返回参数列表，违规时抛出异常。"""
    if not command.strip() or len(command) > 4096:
        raise ValueError("命令为空或过长")
    if any(c in command for c in "\n\r\x00;&|><`$(){}"):
        raise ValueError("禁止命令组合、管道、重定向、替换和展开")
    argv = shlex.split(command)
    name = argv[0]
    if name in DENIED or name not in ALLOWED:
        raise ValueError("命令不在只读白名单中")
    if name == "git":
        if len(argv) < 2 or argv[1] not in GIT_ACTIONS:
            raise ValueError("Git 仅允许 status/diff/log/show/ls-files")
        # 限制 Git 选项，并禁用可能触发外部程序的配置。
        safe_options = {"--short", "--porcelain", "--branch", "--stat", "--name-only",
                        "--name-status", "--oneline", "--cached", "--staged", "--", "-p"}
        for arg in argv[2:]:
            if arg.startswith("-") and arg not in safe_options and not (arg.startswith("-n") and arg[2:].isdigit()):
                raise ValueError("不支持该 Git 选项")
        argv = ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                "-c", "diff.external=", argv[1], *([] if argv[1] not in {"diff", "log", "show"}
                else ["--no-ext-diff", "--no-textconv"]), *argv[2:]]
    if name == "rg":
        # rg 的 --pre 能执行程序，因此只开放列出的查询选项。
        safe_options = {"-n", "-i", "-l", "-F", "-w", "--files", "--", "--hidden"}
        if any(arg.startswith("-") and arg not in safe_options for arg in argv[1:]):
            raise ValueError("不支持该 rg 选项")
    if name in {"ls", "cat", "head", "tail", "wc"}:
        safe_options = {"ls": {"-a", "-l", "-la", "-al", "-h", "-lah", "-1"},
                        "cat": {"-n"}, "head": {"-n"}, "tail": {"-n"}, "wc": {"-l", "-w", "-c"}}[name]
        if any(arg.startswith("-") and arg not in safe_options for arg in argv[1:]):
            raise ValueError("不支持该命令选项")
    # 只读操作同样拒绝显式越界路径。
    # 只检查用户原始参数，跳过上面为 Git 加入的固定配置。
    for arg in shlex.split(command)[1:]:
        if arg.startswith("/") or ".." in Path(arg).parts:
            raise ValueError("命令路径必须位于工作区内")
        if (workspace.root / arg).exists():
            workspace.path(arg)
    return argv


def execute(command, workspace):
    """接收命令和工作区，执行已校验命令，返回退出码及截断后的输出。"""
    argv = validate(command, workspace)
    # 使用精简环境，避免向工具传递模型密钥等凭据。
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(workspace.root),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "RIPGREP_CONFIG_PATH": ""}
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(argv, cwd=workspace.root, env=env, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=subprocess.STDOUT, timeout=10, shell=False)
        except subprocess.TimeoutExpired:
            return "命令超时（10 秒）"
        output.seek(0)
        data = output.read(65537)
    text = data[:65536].decode("utf-8", errors="replace")
    return f"exit_code={result.returncode}\n{text}" + ("\n[输出已截断]" if len(data) > 65536 else "")
