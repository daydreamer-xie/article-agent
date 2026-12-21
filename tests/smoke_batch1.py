"""第一批修复的回归测试（独立数据目录，不触碰 data/ 下的真实数据）。

覆盖：
  1. 发布成功校验（显式断言 / 兜底文案 / 无证据）
  2. 失败不再误标账号在线
  3. 同稿并发只允许一个任务
  4. 启动时修复 publishing / reviewing 卡死态
  5. 修改率双口径与实质修改判定
  6. 备份一致性（含 WAL 数据与图片）
  7. 老库自动补列

运行：.venv/Scripts/python.exe tests/smoke_batch1.py
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import sqlite3
import sys
import threading
import time
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / ".tmpdata"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
os.environ["WENLAN_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

from backend.db import get_db, init_db, now, row_to_dict  # noqa: E402
from backend.services import llm, publisher, review_service  # noqa: E402
from backend.services.review_service import _resolve_publish_account  # noqa: E402
from backend.config import write_settings  # noqa: E402
from backend.routers import settings as settings_router  # noqa: E402
from backend import db as db_module  # noqa: E402

PASSED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print(f"  PASS  {name}")


# ---------------------------------------------------------------- 测试站点
SITE = TMP / "site"
SITE.mkdir()
(SITE / "editor.html").write_text(
    """<!doctype html><html><head><meta charset="utf-8"><title>模拟编辑器</title></head><body>
<h2>模拟编辑器</h2>
<input id="title" placeholder="标题">
<div class="editor" contenteditable="true"></div>
<button id="pub">发布</button>
<script>
const mode = new URLSearchParams(location.search).get('mode') || 'success';
document.querySelector('#pub').addEventListener('click', () => {
  if (mode === 'success') {
    const d = document.createElement('div');
    d.textContent = '发布成功';
    document.body.appendChild(d);
  }
});
</script></body></html>""",
    "utf-8",
)
(SITE / "blank.html").write_text("<html><body><p>没有编辑器</p></body></html>", "utf-8")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(SITE), **kw)

    def log_message(self, *a):
        pass


SERVER = ThreadingHTTPServer(("127.0.0.1", 8801), Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:8801"


# ---------------------------------------------------------------- 数据构造
def add_platform(key: str, steps: list[dict], rules: dict | None = None) -> int:
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO platforms (key,name,category,icon,color,login_url,editor_url,steps,rules,
               builtin,enabled,sort,notes,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (key, key, "测试", "测", "#666", f"{BASE}/editor.html", f"{BASE}/editor.html",
             json.dumps(steps, ensure_ascii=False),
             json.dumps(rules or {}, ensure_ascii=False),
             0, 1, 900, "", now(), now()),
        )
        return int(cur.lastrowid)


def add_account(platform_id: int) -> int:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO accounts (platform_id,name,remark,status,created_at) VALUES (?,?,?,?,?)",
            (platform_id, f"测试账号{platform_id}", "", "offline", now()),
        )
        return int(cur.lastrowid)


def add_draft(platform_id: int, account_id: int | None, status: str = "approved") -> int:
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO drafts (article_id,platform_id,account_id,title,summary,tags,body_md,body_html,
               warnings,status,review_stage,meta,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (None, platform_id, account_id, "测试标题", "", "[]",
             "第一段。\n\n第二段。", "<p>第一段。</p><p>第二段。</p>", "[]",
             status, "human", "{}", now(), now()),
        )
        return int(cur.lastrowid)


def draft_state(draft_id: int) -> dict:
    with get_db() as conn:
        return row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())


def last_record(draft_id: int) -> dict:
    with get_db() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM publish_records WHERE draft_id=? ORDER BY id DESC LIMIT 1", (draft_id,)
        ).fetchone())


def account_state(account_id: int) -> dict:
    with get_db() as conn:
        return row_to_dict(conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone())


def base_steps(mode: str) -> list[dict]:
    return [
        {"action": "goto", "url": f"{BASE}/editor.html?mode={mode}"},
        {"action": "wait_selector", "selector": "#title", "timeout": 15000},
        {"action": "fill", "selector": "#title", "value": "{{title}}"},
        {"action": "set_html", "selector": ".editor", "value": "{{body_html}}"},
        {"action": "click", "text": "发布", "timeout": 10000},
        {"action": "sleep", "ms": 500},
    ]


def main() -> int:
    init_db()

    # ------------------------------------------------------------ 1. 显式断言成功
    p1 = add_platform("t_expect", base_steps("success") + [
        {"action": "expect_text", "text": "发布成功", "timeout": 8000},
    ])
    a1 = add_account(p1)
    d1 = add_draft(p1, a1)
    r1 = publisher.publish_one(d1, headless=True)
    assert r1["status"] == "success", r1
    assert r1["verified"] is True, r1
    assert draft_state(d1)["status"] == "published"
    assert account_state(a1)["status"] == "online"
    ok("显式 expect_text 命中 → 成功且 verified=1")

    # ------------------------------------------------------------ 2. 无断言但页面有成功文案
    p2 = add_platform("t_implicit", base_steps("success"))
    a2 = add_account(p2)
    d2 = add_draft(p2, a2)
    r2 = publisher.publish_one(d2, headless=True)
    assert r2["status"] == "success" and r2["verified"] is True, r2
    ok("未配置断言时，兜底文案命中 → 成功")

    # ------------------------------------------------------------ 3. 无任何成功证据 → 待确认
    p3 = add_platform("t_silent", base_steps("silent"), {"success_timeout_ms": 1200})
    a3 = add_account(p3)
    d3 = add_draft(p3, a3)
    r3 = publisher.publish_one(d3, headless=True)
    assert r3["status"] == "unknown", r3
    assert r3["verified"] is False
    assert draft_state(d3)["status"] == "unverified", draft_state(d3)
    assert account_state(a3)["status"] == "offline", "失败/未校验不得把账号标为在线"
    rec3 = last_record(d3)
    assert rec3["status"] == "unknown" and rec3["verified"] == 0
    ok("无成功证据 → 记为待确认，账号状态不被篡改")

    # ------------------------------------------------------------ 4. 步骤失败 → 失败 + 分类
    p4 = add_platform("t_fail", [
        {"action": "goto", "url": f"{BASE}/blank.html"},
        {"action": "wait_selector", "selector": "#title", "timeout": 2000},
    ])
    a4 = add_account(p4)
    d4 = add_draft(p4, a4)
    r4 = publisher.publish_one(d4, headless=True)
    assert r4["status"] == "failed", r4
    assert r4["error_code"] == "selector_changed", r4
    assert draft_state(d4)["status"] == "failed"
    assert account_state(a4)["status"] == "offline", "步骤失败不得把账号标为在线"
    ok("步骤失败 → failed + error_code=selector_changed，账号保持原状态")

    # ------------------------------------------------------------ 5. 已发布稿默认不可重复发布
    p5 = add_platform("t_repeat", base_steps("success"))
    a5 = add_account(p5)
    d5 = add_draft(p5, a5, status="published")
    try:
        publisher.publish_one(d5, headless=True)
        raise AssertionError("已发布稿在未 force 时不应被再次发布")
    except publisher.PublishBusy:
        pass
    ok("published 状态默认拒绝重复发布（需 force）")

    # ------------------------------------------------------------ 6. 并发只允许一个任务
    p6 = add_platform("t_conc", base_steps("success"))
    a6 = add_account(p6)
    d6 = add_draft(p6, a6)
    results: list[str] = []
    lock = threading.Lock()

    def worker():
        try:
            r = publisher.publish_one(d6, headless=True)
            with lock:
                results.append(r["status"])
        except publisher.PublishBusy:
            with lock:
                results.append("busy")
        except Exception as e:  # noqa: BLE001
            with lock:
                results.append(f"err:{e}")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["busy", "success"], results
    with get_db() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM publish_records WHERE draft_id=?", (d6,)).fetchone()["c"]
    assert n == 1, f"并发产生了 {n} 条发布记录"
    ok("同稿并发：一个成功、一个 busy，只生成一条发布记录")

    # ------------------------------------------------------------ 7. 启动修复中间态
    p7 = add_platform("t_stale", base_steps("success"))
    a7 = add_account(p7)
    d7 = add_draft(p7, a7, status="publishing")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO publish_records (draft_id,account_id,platform_key,status,started_at) VALUES (?,?,?,?,?)",
            (d7, a7, "t_stale", "running", now()),
        )
    fixed = publisher.recover_stale()
    assert draft_state(d7)["status"] == "unverified", draft_state(d7)
    assert last_record(d7)["error_code"] == "interrupted"
    assert fixed["drafts"] >= 1
    ok("启动修复：publishing → 待确认，running 记录 → 中断")

    d8 = add_draft(p7, a7, status="reviewing")
    with get_db() as conn:
        conn.execute("UPDATE drafts SET meta=? WHERE id=?",
                     (json.dumps({"auto_review_queued": "2026-01-01 00:00:00"}), d8))
    review_service.recover_stale()
    st = draft_state(d8)
    assert st["status"] == "pending_review", st
    assert "auto_review_queued" not in (st["meta"] or {}), "投递标记未清理，重启后不会重新排队"
    ok("启动修复：reviewing → 待审，并清理投递标记")

    # ------------------------------------------------------------ 8. 指标口径
    with get_db() as conn:
        conn.execute("DELETE FROM review_records")
        rows = [
            ("approve", 0.0, 0, 1000),
            ("approve", 0.0, 0, 1000),
            ("approve", 0.0, 0, 1000),
            ("edit", 0.002, 2, 1000),      # 微调，不计入实质修改
            ("edit", 0.300, 300, 1000),    # 实质修改
        ]
        for decision, ratio, changed, total in rows:
            conn.execute(
                """INSERT INTO review_records (draft_id,reviewer_type,decision,changed_chars,total_chars,
                   edit_ratio,created_at) VALUES (?,?,?,?,?,?,?)""",
                (d1, "human", decision, changed, total, ratio, now()),
            )
    m = review_service.get_metrics()
    assert m["samples"] == 5, m
    assert m["edit_rate_pct"] == 40.0, m
    assert m["substantive"] == 1 and m["substantive_rate_pct"] == 20.0, m
    assert m["judge_rate_pct"] == 20.0, m
    assert m["edit_rate_char_pct"] == round(302 / 5000 * 100, 2), m
    ok("指标：篇级 40% / 实质 20% / 字符级 6.04%，判据使用实质修改率")

    # ------------------------------------------------------------ 9. 备份一致性
    from backend.config import IMAGES_DIR
    (IMAGES_DIR / "demo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    res = settings_router.backup()
    zpath = pathlib.Path(res["file"])
    assert zpath.exists() and res["size"] > 0
    with zipfile.ZipFile(zpath) as z:
        names = set(z.namelist())
    assert {"app.db", "manifest.json", "images/demo.png"} <= names, names
    with get_db() as conn:
        expect = conn.execute("SELECT COUNT(*) c FROM drafts").fetchone()["c"]
    extract = TMP / "_restore"
    with zipfile.ZipFile(zpath) as z:
        z.extractall(extract)
    conn = sqlite3.connect(str(extract / "app.db"))
    got = conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0]
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
    assert got == expect, f"备份草稿数 {got} != 当前 {expect}"
    ok("备份：SQLite 一致性快照 + 图片 + 校验通过")

    # ------------------------------------------------------------ 10. 老库补列
    old = sqlite3.connect(str(TMP / "old.db"))
    old.row_factory = sqlite3.Row
    old.execute("CREATE TABLE publish_records (id INTEGER PRIMARY KEY, draft_id INTEGER, status TEXT)")
    old.execute("INSERT INTO publish_records (draft_id,status) VALUES (1,'success')")
    db_module._migrate(old)
    cols = {r["name"] for r in old.execute("PRAGMA table_info(publish_records)")}
    assert {"verified", "error_code", "logs"} <= cols, cols
    assert old.execute("SELECT status FROM publish_records").fetchone()["status"] == "success"
    old.close()
    ok("老库自动补列且保留原有数据")

    # ------------------------------------------------------------ 11. 自动发布账号解析
    p8 = add_platform("t_acc_one", [])
    a8 = add_account(p8)
    with get_db() as conn:
        base = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (d1,)).fetchone())
    base["account_id"] = None
    base["platform_id"] = p8
    aid, note = _resolve_publish_account(base)
    assert aid == a8 and "自动绑定" in note, (aid, note)

    p9 = add_platform("t_acc_many", [])
    add_account(p9)
    add_account(p9)
    base["platform_id"] = p9
    aid2, note2 = _resolve_publish_account(base)
    assert aid2 is None and "多个账号" in note2, (aid2, note2)
    ok("账号解析：唯一账号自动绑定，多账号交回人工")

    # ------------------------------------------------------------ 12. 阶段三无账号不硬发
    write_settings({"review_stage": "auto", "auto_publish_enabled": True})
    llm.is_configured = lambda: True
    llm.chat_json = lambda *a, **k: {
        "decision": "approve", "score": 95, "issues": [],
        "revised_title": "", "revised_summary": "", "revised_tags": [],
        "revised_body_markdown": "", "reason": "结构完整",
    }
    d10 = add_draft(p9, None)
    res = review_service.llm_review(d10, auto_publish=True)
    st10 = draft_state(d10)
    assert res["status"] == "approved", res
    assert res.get("publish_blocked"), "多账号场景应阻止自动发布并给出原因"
    assert st10["status"] == "approved", f"应保持已通过而不是失败：{st10['status']}"
    assert (st10["meta"] or {}).get("auto_publish_blocked"), "未记录阻塞原因"
    ok("阶段三多账号未绑定：保持已通过并记录阻塞原因，不置为失败")
    write_settings({"auto_publish_enabled": False, "review_stage": "human"})

    return 0


if __name__ == "__main__":
    try:
        code = main()
    except AssertionError as e:
        print(f"\n  FAIL  {e}")
        SERVER.shutdown()
        raise
    SERVER.shutdown()
    print(f"\n全部通过：{len(PASSED)} 项")
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
