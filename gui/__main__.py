"""Launch the PrivacyGate native desktop console and its local gateway."""

import argparse
from pathlib import Path

from PySide6.QtWidgets import QApplication

from .app import MainWindow
from MiniAgent.miniagent.input_method import configure_input_method


# 解析启动参数，创建桌面窗口并启动 Qt 事件循环。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787, help="Local gateway port")
    parser.add_argument("--data-dir", type=Path, help="Gateway data directory when starting a new process")
    parser.add_argument("--manual-detectors", action="store_true", help="Use externally started local detectors")
    parser.add_argument("--connect-only", action="store_true", help="Connect to an existing local gateway")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.data_dir:
        args.data_dir = args.data_dir.resolve()
    configure_input_method()
    app = QApplication([])
    app.setApplicationName("PrivacyGate")
    app.setStyle("Fusion")
    window = MainWindow(args)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
