import json
from pathlib import Path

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


def api_key(config):
    """接收单个模型配置，从 api_key 配置字段返回 API Key。"""
    key = config.get("api_key", "")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("模型 API Key 未配置（本地服务无鉴权时可填 EMPTY）")
    return key
