import json
from pathlib import Path
from urllib.parse import urlsplit

# 配置跟随安装位置，启动目录只用于确定工作区。
INSTALL_ROOT = Path(__file__).resolve().parent.parent
DATA_ROOT = INSTALL_ROOT / ".miniagent"


def load_settings():
    """读取并校验安装目录的模型配置，返回配置字典。"""
    path = DATA_ROOT / "settings.json"
    if not path.exists():
        raise ValueError(f"请先复制 {DATA_ROOT / 'settings.example.json'} 到 {path} 并配置模型")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data.get("models"), dict) or not data["models"]:
        raise ValueError("settings.json 需要非空 models 对象")
    if data.get("default_model") not in data["models"]:
        raise ValueError("default_model 必须是 models 中的别名")
    for alias, model in data["models"].items():
        if not isinstance(model, dict) or not model.get("model") or not model.get("base_url"):
            raise ValueError(f"模型 {alias} 缺少 model 或 base_url")
    return data


# 判断模型服务地址是否指向本机。
def is_loopback(config):
    return urlsplit(config.get("base_url", "")).hostname in {"127.0.0.1", "::1", "localhost"}


def api_key(config):
    """读取配置中的 API Key，回环地址可以省略该字段。"""
    key = config.get("api_key", "")
    if "api_key" not in config and is_loopback(config):
        return None
    if not isinstance(key, str) or not key.strip():
        raise ValueError("模型 API Key 未配置")
    return key


def save_settings(settings):
    """Use the same local JSON configuration as the terminal client."""
    from tempfile import NamedTemporaryFile
    DATA_ROOT.mkdir(parents=True, mode=0o700, exist_ok=True)
    with NamedTemporaryFile("w", dir=DATA_ROOT, encoding="utf-8", delete=False) as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)
    Path(f.name).replace(DATA_ROOT / "settings.json")
