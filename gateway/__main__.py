"""Run the PrivacyGate HTTP server on the local machine."""

import argparse
from pathlib import Path
import sqlite3
import sys

import uvicorn
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .accounts import Accounts
from .profiles import ProfileStore
from .resources import check_resources
from .api import create_app
from .config import load_settings
from .errors import GatewayError


# 解析网关启动参数，初始化配置和依赖并启动 HTTP 服务。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="Existing single-user settings to import on first run")
    parser.add_argument("--data-dir", type=Path,
                        default=Path(__file__).resolve().parent.parent / ".privacygate",
                        help="Directory for persistent profiles and detector configuration")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--manual-detectors", action="store_true", help="Use externally started local detectors")
    parser.add_argument("--grant-admin", metavar="USERNAME", help="Grant an existing local account admin rights and exit")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    try:
        initialized = (args.data_dir / "service.json").is_file()
        if args.grant_admin is not None:
            if not initialized or not (args.data_dir / "accounts.sqlite3").is_file():
                parser.error("This data directory has no accounts.")
            Accounts(ProfileStore(args.data_dir, None)).grant_admin(args.grant_admin)
            print("Administrator enabled. Sign in again to access account management.")
            return
        for warning in check_resources(local_models=not args.manual_detectors):
            print(f"资源检查 · {warning}", file=sys.stderr, flush=True)
        settings = load_settings(args.config) if args.config and not initialized else None
        app = create_app(settings, data_dir=args.data_dir, auto_detectors=not args.manual_detectors)
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    except (OSError, sqlite3.Error) as error:
        parser.error(f"无法读写本地资源，请检查数据目录、文件权限和磁盘空间。{error}")
    except (ValueError, TypeError, KeyError, GatewayError) as error:
        parser.error(f"无法加载网关配置，请检查 service.json 和用户配置。{error}")
    print(f"Harness Base URL: http://127.0.0.1:{args.port}/v1", flush=True)
    print(f"Terminal management: {sys.executable} -m gateway.manage --port {args.port}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
