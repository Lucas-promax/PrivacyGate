"""Desktop-side account and inference file transfers. The gateway never opens client paths."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from PySide6.QtWidgets import QFileDialog, QMessageBox

from gateway.http_json import reject_constant, unique_object
from gateway.storage.persistence import LIMIT, encode


# 读取并验证本地导入文件的数据。
def read_data(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError("请选择普通文件。")
    with path.open("rb") as source:
        data = source.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("文件超过 32 MiB。")
    try:
        result = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object, parse_constant=reject_constant)
        encode(result)
    except (ValueError, RecursionError):
        raise ValueError("文件损坏或不是有效的 UTF-8 JSON。") from None
    if not isinstance(result, dict) or result.get("format") not in ("privacygate-export-v1", "privacygate-backup-v1"):
        raise ValueError("请选择 PrivacyGate 导出的用户数据或加密备份。")
    return result


# 将导出数据写入指定本地文件。
def write_data(path, data):
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("请保存到普通文件，不能覆盖目录或符号链接。")
    payload = encode(data)
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            # 临时文件完整写入后再替换目标，避免保存失败时留下半份数据。
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


# 打开文件保存对话框并处理写入结果。
def save_dialog(app, name, data):
    epoch = app.epoch
    path = QFileDialog.getSaveFileName(app, "保存到本机（文件可能包含隐私）", name, "JSON 文件 (*.json)")[0]
    if not path or epoch != app.epoch:
        return
    try:
        write_data(path, data)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        app.notice(f"保存失败，请检查路径、写入权限和剩余空间。{error}", error=True)
        return
    app.notice(f"已保存到 {path}")


# 请求网关生成账号导出数据并保存到本地。
def export_account(app, kind):
    app.request("GET", f"/account/{kind}", timeout=60000,
                callback=lambda data: save_dialog(app, f"privacygate-{kind}.json", data))


# 读取本地账号导入数据并提交网关恢复流程。
def import_account(app):
    epoch = app.epoch
    path = QFileDialog.getOpenFileName(app, "选择用户数据或备份", "", "JSON 文件 (*.json)")[0]
    if not path or epoch != app.epoch:
        return
    try:
        data = read_data(path)
    except (OSError, ValueError) as error:
        app.notice(f"读取失败，请检查文件和权限。{error}", error=True)
        return

    # 导入后使旧请求失效，重新加载账号配置及依赖它的页面。
    def restored(result):
        app.preview.clear_text()
        app.debug_page.clear()
        app.semantic_revision += 1
        app.avatar_request += 1
        app.load_avatar()
        app.load_semantic()
        app.reload_routes()
        app.account.refresh()
        app.notice(f"已导入 {result['routes']} 条路由和 {result['rules']} 条语义规则。请核对路由和密钥。")

    # 展示导入范围和上游变更，确认后携带当前配置版本提交。
    def confirm(profile):
        backup = data["format"] == "privacygate-backup-v1"
        effect = ("将恢复本机备份中的密钥，并合并审计、会话和持久映射。" if backup else
                  "仅同名且地址相同的路由沿用现有密钥。其他路由需重新配置密钥。")
        if not backup:
            settings = data.get("settings")
            if not isinstance(settings, dict) or not isinstance(settings.get("routes"), dict):
                app.notice("用户配置缺少路由信息，未导入。", error=True)
                return
            active = settings.get("active_route")
            route = settings["routes"].get(active) if isinstance(active, str) else None
            address = route.get("base_url") if isinstance(route, dict) else None
            effect += f"审计和会话摘要仅供查阅。\n导入后当前上游 · {address or '未指定'}"
            if settings.get("gate3_failure") == "continue":
                effect += "\n对话优先已启用，检测失败时可能发送原文。"
        text = (f"将替换 {app.identity['username']} 的路由、语义规则、隐私设置和头像。{effect}\n"
                "导入可能改变上游地址和失败时的发送策略。请只导入可信文件。继续？")
        if QMessageBox.question(app, "确认导入", text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            if epoch == app.epoch:
                app.request("POST", "/account/import", body={"config_version": profile["config_version"], "data": data},
                            callback=restored, timeout=60000)

    app.request("GET", f"/admin/profiles/{app.identity['profile_id']}", callback=confirm)
