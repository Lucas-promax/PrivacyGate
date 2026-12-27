"""Interactive terminal management for a running local PrivacyGate service."""

import argparse
from getpass import getpass
import json
from urllib.parse import quote

import httpx

from .errors import GatewayError


class Menu:
    # 保存管理客户端和当前登录状态。
    def __init__(self, client):
        self.client = client
        self.identity = None

    # 向运行中的网关发送管理请求并返回响应。
    def call(self, method, path, data=None):
        headers = {"Authorization": f"Bearer {self.identity['token']}"} if self.identity else {}
        try:
            response = self.client.request(method, path, headers=headers, json=data)
            payload = response.json()
        except httpx.HTTPError:
            raise ValueError("无法连接网关，请确认服务已经启动。") from None
        except ValueError:
            raise ValueError(f"网关返回 HTTP {response.status_code}。") from None
        if response.is_error:
            message = payload.get("error", {}).get("message", f"HTTP {response.status_code}")
            if response.status_code == 401 and self.identity:
                self.identity = None
            raise GatewayError(response.status_code, "management_error", message)
        return payload

    # 交互式登录本地账号。
    def sign_in(self, register=False):
        username = input("用户名：").strip()
        password = getpass("密码：")
        if register and password != getpass("确认密码："):
            raise ValueError("两次输入的密码不同。")
        body = {"username": username, "password": password}
        if register:
            self.call("POST", "/auth/register", body)
        self.identity = self.call("POST", "/auth/login", body)

    # 查询并展示账号的上游路由。
    def view_routes(self):
        result = self.call("GET", "/account/routes")
        if not result["routes"]:
            print("还没有配置上游。")
        for route in result["routes"]:
            mark = "*" if route["alias"] == result["active_route"] else " "
            key_status = "已保存 Key" if route["has_api_key"] else "无 Key"
            print(f"{mark} {route['alias']}  {route['model']}  {route['base_url']}  "
                  f"等级 {route['level']}  {route['mode']}  {key_status}")
        return result

    # 交互式填写并保存路由配置。
    def edit_route(self):
        result = self.view_routes()
        alias = input("输入新别名或已有别名：").strip()
        old = next((route for route in result["routes"] if route["alias"] == alias), {})
        url = input(f"上游 Base URL [{old.get('base_url', '例如 https://api.deepseek.com/v1')}]：").strip()
        model = input(f"上游模型名 [{old.get('model', '必填')}]：").strip()
        level = int(input(f"检测等级 1 规则 / 2 加实体 / 3 加语义 [{old.get('level', 1)}]：").strip()
                    or old.get("level", 1))
        mode = input(f"处理模式 redact 出站脱敏、正文恢复 / block 出站阻断 "
                     f"[{old.get('mode', 'redact')}]：").strip() or old.get("mode", "redact")
        body = {"base_url": url or old.get("base_url"), "model": model or old.get("model"),
                "level": level, "mode": mode}
        if level == 3:
            existing = " | ".join(old.get("policies", ()))
            value = input(f"语义策略，多条用 | 分隔 [{existing or '必填'}]：").strip()
            if value or not old.get("semantic_refs"):
                body["policies"] = [item.strip() for item in (value or existing).split("|") if item.strip()]
        key_action = input("上游 Key  1 设置新 Key / 2 清除 Key / 回车保留：").strip()
        if key_action == "1":
            key = getpass("上游 API Key：")
            if not key:
                raise ValueError("新 Key 不能为空。选择清除可配置无 Key 的服务。")
            body["api_key"] = key
        elif key_action == "2":
            body["api_key"] = ""
        elif key_action:
            raise ValueError("请选择 1、2 或回车。")
        self.call("PUT", f"/account/routes/{quote(alias, safe='')}", body)
        print("上游已保存。")

    # 切换当前使用的上游路由。
    def activate(self):
        self.view_routes()
        alias = input("设为当前上游的别名：").strip()
        self.call("POST", "/account/active-route", {"alias": alias})
        print(f"当前上游已切换到 {alias}。Harness 的模型填 default。")

    # 删除选定路由。
    def remove_route(self):
        self.view_routes()
        alias = input("输入要移除的上游别名：").strip()
        if alias and input(f"再次输入 {alias} 确认：").strip() == alias:
            self.call("DELETE", f"/account/routes/{quote(alias, safe='')}")
            print("上游已移除。")

    # 创建客户端接入令牌。
    def create_token(self):
        label = input("接入令牌用途 [MiniAgent]：").strip() or "MiniAgent"
        token = self.call("POST", "/account/tokens", {"label": label})
        print("令牌只在创建时显示。把下面这项加到 MiniAgent 的 models 对象中。")
        config = {"privacygate": {
            "base_url": f"{str(self.client.base_url).rstrip('/')}/v1",
            "model": "default",
            "api_key": token["token"],
        }}
        print(json.dumps(config, ensure_ascii=False, indent=2))

    # 撤销选中的接入令牌。
    def revoke_token(self):
        items = self.call("GET", "/account/tokens")["tokens"]
        for token in items:
            print(f"{token['id']}  {token['label']}")
        if items:
            key = input("要撤销的令牌 ID，按回车返回：").strip()
            if key:
                self.call("DELETE", f"/account/tokens/{quote(key, safe='')}")
                print("令牌已撤销。")
        else:
            print("没有接入令牌。")

    # 查询并输出审计事件。
    def audit(self):
        result = self.call("GET", f"/admin/profiles/{self.identity['profile_id']}/audit?limit=10")
        if not result["events"]:
            print("还没有模型请求。")
        for event in result["events"]:
            print(f"{event['request_id']}  {event['model'] or '-'}  {event['action']}  "
                  f"{event['elapsed_ms']} ms  {event['hits']}")

    # 退出当前账号。
    def sign_out(self):
        if self.identity:
            self.call("POST", "/auth/logout")
            self.identity = None

    # 请求网关预热当前路由的检测器。
    def warmup(self):
        result = self.call("POST", "/account/warmup")
        if result["auto_detectors"]:
            print(f"当前上游 {result['alias']} 的所需检测器已就绪。")
        else:
            print("网关配置为手动启动检测器。")

    # 运行终端管理菜单的交互循环。
    def run(self):
        self.call("GET", "/health")
        actions = {"1": self.view_routes, "2": self.edit_route, "3": self.activate,
                   "4": self.create_token, "5": self.revoke_token, "6": self.audit,
                   "7": self.remove_route, "8": self.sign_out, "9": self.warmup}
        while True:
            try:
                if self.identity:
                    print(f"\nPrivacyGate · {self.identity['username']}\n"
                          "1 查看上游   2 新增或修改上游   3 切换当前上游\n"
                          "4 生成接入令牌   5 管理和撤销令牌   6 查看审计\n"
                          "7 移除上游   8 退出登录   9 预热检测器   0 结束")
                    choice = input("选择：").strip()
                    if choice == "0":
                        self.sign_out()
                        return
                    if choice in actions:
                        actions[choice]()
                    else:
                        print("请选择菜单中的编号。")
                else:
                    choice = input("\nPrivacyGate  1 注册 / 2 登录 / 0 结束：").strip()
                    if choice == "0":
                        return
                    if choice in ("1", "2"):
                        self.sign_in(register=choice == "1")
                    else:
                        print("请选择菜单中的编号。")
            except (ValueError, GatewayError) as error:
                print(error)


# 解析命令行参数并启动管理菜单。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=110) as client:
        menu = Menu(client)
        try:
            menu.run()
        except (EOFError, KeyboardInterrupt):
            print()
            try:
                menu.sign_out()
            except (ValueError, GatewayError):
                pass
        except (ValueError, GatewayError) as error:
            parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
