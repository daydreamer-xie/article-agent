"""桌面启动器：本地服务 + 原生窗口（pywebview），失败时回退默认浏览器。

用法：
    python launcher.py            # 优先原生窗口
    python launcher.py --browser  # 强制使用浏览器
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from backend.app import app
from backend.config import APP_NAME, HOST, LOG_LEVEL, PORT


def _free_port(preferred: int = 8765) -> int:
    bind_host = "127.0.0.1" if HOST in ("127.0.0.1", "localhost") else "0.0.0.0"
    for port in (preferred, preferred + 1, preferred + 2, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind((bind_host, port))
                return s.getsockname()[1]
        except OSError:
            continue
    return preferred


def _wait_ready(url: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", action="store_true", help="使用默认浏览器打开")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(app, host=HOST, port=port, log_level=LOG_LEVEL, access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    if not _wait_ready(url + "/api/health"):
        print("[错误] 本地服务启动失败，请检查端口占用或依赖安装。")
        return 1

    print(f"{APP_NAME} 已启动：{url}")
    print("关闭此窗口即可退出程序。")

    if not args.browser:
        try:
            import webview  # type: ignore

            window = webview.create_window(
                APP_NAME, url, width=1480, height=940,
                min_size=(1180, 720), text_select=True,
            )
            webview.start(debug=False)
            server.should_exit = True
            return 0
        except Exception as e:
            print(f"[提示] 原生窗口不可用（{e}），改用默认浏览器。")

    webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
