"""界面回归：用真实浏览器加载本地服务，检查草稿列表与详情的账号绑定控件。

运行前需先启动服务：.venv/Scripts/python.exe -m uvicorn backend.app:app --port 8791
"""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8791"
OUT = pathlib.Path(__file__).resolve().parent / "shots"
OUT.mkdir(exist_ok=True)


def api(path: str, body=None, method="GET"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def main() -> int:
    errs: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("console", lambda m: errs.append(f"[{m.type}] {m.text}") if m.type == "error" else None)
        page.on("pageerror", lambda e: errs.append(f"[pageerror] {e}"))

        page.goto(f"{BASE}/#/drafts", wait_until="networkidle")
        page.wait_for_selector("table.table", timeout=20000)
        page.screenshot(path=str(OUT / "drafts_list.png"), full_page=True)

        # 打开第一篇草稿详情
        page.locator("[data-open]").first.click()
        page.wait_for_selector(".modal .detail-side", timeout=15000)
        page.wait_for_timeout(600)
        has_sel = page.locator("#accSel").count()
        has_btn = page.locator("#bindBtn").count()
        page.screenshot(path=str(OUT / "draft_detail.png"), full_page=False)
        page.locator(".modal-close").first.click()

        # 解绑后应出现「绑定账号」快捷入口
        api("/api/drafts/1/bind", {"account_id": None}, "POST")
        page.reload(wait_until="networkidle")
        page.wait_for_selector("table.table", timeout=20000)
        bind_btn = page.locator("[data-bind]").count()
        page.screenshot(path=str(OUT / "drafts_unbound.png"), full_page=True)

        # 还原绑定
        api("/api/drafts/1/bind", {"account_id": 3}, "POST")

        # 发布中心
        page.goto(f"{BASE}/#/publish", wait_until="networkidle")
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUT / "publish_center.png"), full_page=True)

        browser.close()

    print("详情页账号下拉:", has_sel, "| 保存按钮:", has_btn)
    print("未绑定时列表快捷绑定按钮:", bind_btn)
    print("控制台错误:", errs or "无")
    return 0 if (has_sel == 1 and has_btn == 1 and bind_btn >= 1 and not errs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
