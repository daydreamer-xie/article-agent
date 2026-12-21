"""容器化适配回归测试（不触碰 data/ 下的真实数据）。

覆盖：
  1. win_clipboard 不在模块顶层导入 wintypes，非 Windows 环境安全降级
  2. 环境变量覆盖 settings.json（浏览器通道、发布模式）
  3. WENLAN_CDP_URL 让 preflight 返回 cdp_mode 提示
  4. WENLAN_API_TOKEN 的 Basic Auth 中间件：放行健康检查、拒绝错误口令
  5. 交付文件齐备（Dockerfile / compose / CI / 文档）

运行：.venv/Scripts/python.exe tests/smoke_container.py
"""
from __future__ import annotations

import asyncio
import base64
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = pathlib.Path(tempfile.mkdtemp(prefix="wenlan_container_"))
os.environ["WENLAN_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASSED: list[str] = []
FAILED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print(f"  PASS  {name}")


def check(cond: bool, name: str, detail: str = "") -> None:
    if cond:
        ok(name)
    else:
        FAILED.append(name)
        print(f"  FAIL  {name} {detail}")


def test_clipboard_import() -> None:
    src = (ROOT / "backend/services/win_clipboard.py").read_text("utf-8")
    check("from ctypes import wintypes" not in src,
          "win_clipboard 顶层不导入 wintypes", "（Linux 容器会因该导入崩溃）")
    import backend.services.win_clipboard as wc
    old = sys.platform
    try:
        sys.platform = "linux"
        check(wc.set_html_clipboard("<b>x</b>", "x") is False,
              "非 Windows 环境剪贴板写入安全返回 False")
    finally:
        sys.platform = old


def test_env_override() -> None:
    os.environ["WENLAN_PUBLISH_MODE"] = "semi"
    os.environ["WENLAN_BROWSER_CHANNEL"] = ""
    try:
        from backend.config import read_settings
        s = read_settings()
        check(s["publish_mode"] == "semi" and s["browser_channel"] == "",
              "环境变量优先级高于 settings.json", f"实际 mode={s['publish_mode']}")
    finally:
        os.environ.pop("WENLAN_PUBLISH_MODE", None)
        os.environ.pop("WENLAN_BROWSER_CHANNEL", None)


def test_cdp_preflight() -> None:
    env = os.environ.copy()
    env["WENLAN_CDP_URL"] = "http://127.0.0.1:9222"
    code = (
        "from backend.services import publisher; "
        "p = publisher.preflight(); "
        "print('CDP_MARK', any(w['code'] == 'cdp_mode' for w in p['warnings']))"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, timeout=60)
    check("CDP_MARK True" in r.stdout, "CDP 模式在 preflight 中明确提示",
          f"stdout={r.stdout[-200:]} stderr={r.stderr[-200:]}")


def test_basic_auth() -> None:
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from backend.app import BasicAuthMiddleware

    mw = BasicAuthMiddleware(app=None, token="s3cret")  # type: ignore[arg-type]

    async def fake_next(_req):
        return JSONResponse({"ok": True})

    def make(path: str, header: str | None = None) -> Request:
        headers = [(b"authorization", header.encode())] if header else []
        scope = {
            "type": "http", "method": "GET", "path": path, "headers": headers,
            "query_string": b"", "scheme": "http", "server": ("test", 80),
            "client": ("test", 1234),
        }
        return Request(scope)

    async def run():
        health = await mw.dispatch(make("/api/health"), fake_next)
        denied = await mw.dispatch(make("/api/drafts"), fake_next)
        good = "Basic " + base64.b64encode(b"any:s3cret").decode()
        bad = "Basic " + base64.b64encode(b"any:wrong").decode()
        allowed = await mw.dispatch(make("/api/drafts", good), fake_next)
        rejected = await mw.dispatch(make("/api/drafts", bad), fake_next)
        return health.status_code, denied.status_code, allowed.status_code, rejected.status_code

    codes = asyncio.run(run())
    check(codes == (200, 401, 200, 401), "Basic Auth 放行健康检查和正确口令", f"codes={codes}")


def test_deliverables() -> None:
    required = [
        "Dockerfile", "docker-compose.yml", ".env.example", ".dockerignore",
        ".gitignore", ".github/workflows/ci.yml", "docs/Docker部署.md",
    ]
    missing = [f for f in required if not (ROOT / f).exists()]
    check(not missing, "部署与 CI 文件齐备", f"缺失={missing}")
    check("HEALTHCHECK" in (ROOT / "Dockerfile").read_text("utf-8"),
          "Dockerfile 含健康检查")


def main() -> int:
    print("容器化适配回归测试")
    for fn in (test_clipboard_import, test_env_override, test_cdp_preflight,
               test_basic_auth, test_deliverables):
        try:
            fn()
        except Exception as e:
            FAILED.append(fn.__name__)
            print(f"  FAIL  {fn.__name__}: {e}")
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n通过 {len(PASSED)} 项，失败 {len(FAILED)} 项")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
