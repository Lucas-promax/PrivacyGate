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
