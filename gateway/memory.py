"""Linux/WSL headroom, excluding swap and respecting nested cgroup v2 limits."""
from pathlib import Path

MIB = 1024**2


# 读取 Linux 和 cgroup 内存限制，返回可用内存字节数。
def headroom(proc=Path("/proc"), cgroup=Path("/sys/fs/cgroup")):
    try:
        mem = {line.split()[0]: int(line.split()[1]) * 1024
               for line in (proc / "meminfo").read_text().splitlines()
               if line.startswith(("MemTotal:", "MemAvailable:"))}
        total, free = mem["MemTotal:"], mem["MemAvailable:"]
    except (OSError, KeyError, ValueError, IndexError):
        return None
    current = cgroup
    try:
        for line in (proc / "self/cgroup").read_text().splitlines():
            if line.startswith("0::") and ".." not in Path(line[3:]).parts:
                current = cgroup / line[3:].lstrip("/")
    except OSError:
        pass
    # 逐层检查父级内存限制，取当前进程实际能用的最小额度。
    while True:
        try:
            limit = int((current / "memory.max").read_text())
            used = int((current / "memory.current").read_text())
            total, free = min(total, limit), min(free, limit - used)
        except (OSError, ValueError):
            pass
        if current == cgroup:
            break
        current = current.parent
    # Leave system services and the desktop room for short allocation bursts.
    reserve = min(2048*MIB, max(512*MIB, total // 8))
    return free - reserve


# Bound both one inference and accumulated work from many small history fields.
MAX_FIELD_CHARS = 1536
MAX_MODEL_CHARS = 8192
MAX_MODEL_FIELDS = 48


# 判断预留系统内存后是否还有足够空间运行模型。
def model_pressure():
    available = headroom()
    return available is not None and available < 512 * MIB


# 判断当前路由是否需要启动本地检测模型。
def uses_local_detector(route, models):
    return (route.gate2 and "gate2" not in models) or (route.gate3_enabled and "gate3" not in models)


def history_over_budget(messages, *, local=True):
    """Cheap preflight before starting workers. Protocol validation still runs in chat."""
    remaining = MAX_MODEL_CHARS
    fields = MAX_MODEL_FIELDS

    # 递归统计消息中的文本字段，遇到超限项立即停止。
    def exceeds(value):
        nonlocal remaining, fields
        if isinstance(value, str):
            # 累计整段历史的字符数和字段数，本地模型还要检查单个字段长度。
            remaining -= len(value)
            fields -= 1
            return (local and len(value) > MAX_FIELD_CHARS) or remaining < 0 or fields < 0
        if isinstance(value, list):
            return any(exceeds(item) for item in value)
        if isinstance(value, dict):
            return any(exceeds(item) for key, item in value.items() if key not in
                       {"role", "type", "id", "name", "tool_call_id"})
        return False

    return len(messages) > MAX_MODEL_FIELDS or exceeds(messages)
