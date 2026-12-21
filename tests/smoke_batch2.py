"""第二批修复的回归测试（独立数据目录，不触碰 data/ 下的真实数据）。

覆盖：
  1. 草稿详情未绑定账号时返回 None（而非空对象，避免前端误判为已绑定）
  2. 账号绑定：绑定 / 更换 / 解绑，跨平台绑定被拒绝
  3. 发布时未绑定账号且平台只有一个账号 → 自动补绑
  4. 发布时未绑定账号且平台有多个账号 → 明确报错并提示人工选择
  5. 批量发布时未绑定账号逐个报出原因，不整批静默失败
  6. 前置校验 preflight：auto 缺组件 / 平台无发布步骤 → 阻断；semi → 仅提示
  7. auto 模式缺组件时抛 PublishPreflightError，且草稿不卡在「发布中」
  8. 半自动发布不提交、不误标已发布，记录 error_code=manual

运行：.venv/Scripts/python.exe tests/smoke_batch2.py
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / ".tmpdata2"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
os.environ["WENLAN_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

from fastapi import HTTPException  # noqa: E402

from backend.db import get_db, init_db, now, row_to_dict  # noqa: E402
from backend.routers import drafts as drafts_router  # noqa: E402
from backend.services import draft_service, publisher  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print(f"  PASS  {name}")


def fail(name: str, detail: str) -> None:
    FAILED.append(f"{name}: {detail}")
    print(f"  FAIL  {name} -> {detail}")


def check(name: str, cond: bool, detail: str = "") -> None:
    ok(name) if cond else fail(name, detail or "断言不成立")


# ---------------------------------------------------------------- 造数据

STEPS = [
    {"action": "goto", "url": "about:blank", "name": "打开页面"},
    {"action": "wait_selector", "selector": "#title", "name": "等待编辑器"},
]


def add_platform(key: str, name: str, steps: list[dict] | None = None, editor_url: str = "") -> int:
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO platforms (key,name,category,icon,color,login_url,editor_url,steps,rules,
               builtin,enabled,sort,notes,created_at,updated_at)
               VALUES (?,?,'图文','测','#333','',?,?,?,0,1,100,'',?,?)""",
            (key, name, editor_url, json.dumps(STEPS if steps is None else steps, ensure_ascii=False),
             json.dumps({"title_min": 1, "title_max": 64, "body_max_chars": 20000}, ensure_ascii=False),
             now(), now()),
        )
        return int(cur.lastrowid)


def add_account(platform_id: int, name: str, status: str = "online") -> int:
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO accounts (platform_id,name,remark,profile_dir,status,extra,created_at)
               VALUES (?,?,'','',?,'{}',?)""",
            (platform_id, name, status, now()),
        )
        return int(cur.lastrowid)


def add_draft(platform_id: int, account_id: int | None = None, title: str = "测试稿") -> int:
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO drafts (article_id,platform_id,account_id,title,summary,tags,body_md,body_html,
               warnings,status,review_stage,meta,created_at,updated_at)
               VALUES (NULL,?,?,?,'','[]','正文内容','<p>正文内容</p>','[]','approved','human','{}',?,?)""",
            (platform_id, account_id, title, now(), now()),
        )
        return int(cur.lastrowid)


def draft_status(draft_id: int) -> str:
    with get_db() as conn:
        return row_to_dict(conn.execute("SELECT status FROM drafts WHERE id=?", (draft_id,)).fetchone())["status"]


def last_record(draft_id: int) -> dict:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM publish_records WHERE draft_id=? ORDER BY id DESC LIMIT 1", (draft_id,)
        ).fetchone()
    return row_to_dict(row)


# ---------------------------------------------------------------- 用例

def test_detail_unbound_is_none() -> None:
    pid = add_platform("p_none", "未绑定平台")
    did = add_draft(pid)
    detail = drafts_router._draft_detail(did)
    check("未绑定账号时 detail.account 为 None", detail["account"] is None, repr(detail["account"]))
    check("未绑定账号时 account_bound=False", detail["account_bound"] is False, repr(detail.get("account_bound")))
    # 绑定后应为对象
    aid = add_account(pid, "账号A")
    drafts_router.bind_account(did, drafts_router.BindIn(account_id=aid))
    detail = drafts_router._draft_detail(did)
    check("绑定后 detail.account 为对象", isinstance(detail["account"], dict) and detail["account"]["id"] == aid,
          repr(detail["account"]))
    check("绑定后 account_bound=True", detail["account_bound"] is True, repr(detail.get("account_bound")))


def test_bind_change_and_unbind() -> None:
    pid = add_platform("p_bind", "绑定平台")
    other_pid = add_platform("p_bind_other", "别的平台")
    did = add_draft(pid)
    a1 = add_account(pid, "账号1")
    a2 = add_account(pid, "账号2")
    a_other = add_account(other_pid, "异平台账号")

    drafts_router.bind_account(did, drafts_router.BindIn(account_id=a1))
    check("首次绑定生效", drafts_router._draft_detail(did)["account_id"] == a1)

    drafts_router.bind_account(did, drafts_router.BindIn(account_id=a2))
    check("已绑定后可更换账号", drafts_router._draft_detail(did)["account_id"] == a2)

    try:
        drafts_router.bind_account(did, drafts_router.BindIn(account_id=a_other))
        check("跨平台绑定被拒绝", False, "未抛异常")
    except HTTPException as e:
        check("跨平台绑定被拒绝", e.status_code == 400 and "平台不匹配" in str(e.detail), str(e.detail))

    drafts_router.bind_account(did, drafts_router.BindIn(account_id=None))
    check("可解绑账号", drafts_router._draft_detail(did)["account_id"] is None)


def test_publish_autobind_single() -> None:
    pid = add_platform("p_auto1", "单账号平台")
    did = add_draft(pid)
    aid = add_account(pid, "唯一账号")
    drafts_router.publish(did, drafts_router.PublishIn())
    check("平台仅一个账号时发布自动补绑", drafts_router._draft_detail(did)["account_id"] == aid,
          repr(drafts_router._draft_detail(did)["account_id"]))


def test_publish_multiple_accounts_blocked() -> None:
    pid = add_platform("p_auto2", "多账号平台")
    did = add_draft(pid)
    add_account(pid, "账号甲")
    add_account(pid, "账号乙")
    try:
        drafts_router.publish(did, drafts_router.PublishIn())
        check("多账号未绑定时拒绝发布", False, "未抛异常")
    except HTTPException as e:
        check("多账号未绑定时拒绝发布", e.status_code == 400 and "多个账号" in str(e.detail), str(e.detail))
    check("多账号未绑定时不改动账号", drafts_router._draft_detail(did)["account_id"] is None)


def test_batch_reports_unbound() -> None:
    pid = add_platform("p_batch", "批量平台")
    d1 = add_draft(pid)
    d2 = add_draft(pid)
    add_account(pid, "甲")
    add_account(pid, "乙")
    try:
        drafts_router.batch_publish(drafts_router.BatchPublishIn(ids=[d1, d2]))
        check("批量发布逐个报出未绑定草稿", False, "未抛异常")
    except HTTPException as e:
        msg = str(e.detail)
        check("批量发布逐个报出未绑定草稿", e.status_code == 400 and f"#{d1}" in msg and f"#{d2}" in msg, msg)


def test_preflight() -> None:
    pid = add_platform("p_pre", "校验平台")
    did = add_draft(pid, add_account(pid, "账号"))

    real = publisher._has_playwright
    try:
        publisher._has_playwright = False
        pre = publisher.preflight([did], "auto")
        check("auto 缺组件时阻断", not pre["ok"] and any(b["code"] == "no_playwright" for b in pre["blockers"]),
              json.dumps(pre, ensure_ascii=False))

        pre = publisher.preflight([did], "semi")
        check("semi 模式不阻断", pre["ok"] is True, json.dumps(pre, ensure_ascii=False))
        check("semi 模式给出不提交提示",
              any(w["code"] == "semi_mode" for w in pre["warnings"]), json.dumps(pre, ensure_ascii=False))
    finally:
        publisher._has_playwright = real

    # 平台未配置发布步骤
    pid2 = add_platform("p_nosteps", "无步骤平台", steps=[])
    did2 = add_draft(pid2, add_account(pid2, "账号"))
    pre = publisher.preflight([did2], "auto")
    check("平台无发布步骤时阻断", not pre["ok"] and any(b["code"] == "no_steps" for b in pre["blockers"]),
          json.dumps(pre, ensure_ascii=False))

    # 未绑定账号
    pid3 = add_platform("p_noacc", "无账号平台")
    did3 = add_draft(pid3)
    pre = publisher.preflight([did3], "auto")
    check("未绑定账号时阻断", not pre["ok"] and any(b["code"] == "no_account" for b in pre["blockers"]),
          json.dumps(pre, ensure_ascii=False))


def test_auto_without_playwright_keeps_status() -> None:
    pid = add_platform("p_guard", "守卫平台")
    did = add_draft(pid, add_account(pid, "账号"))
    real = publisher._has_playwright
    try:
        publisher._has_playwright = False
        try:
            publisher.publish_one(did, mode="auto")
            check("auto 缺组件抛 PublishPreflightError", False, "未抛异常")
        except publisher.PublishPreflightError:
            check("auto 缺组件抛 PublishPreflightError", True)
        check("前置校验失败不占用草稿状态", draft_status(did) == "approved", draft_status(did))
        try:
            publisher.start_publish_async([did], mode="auto")
            check("异步入口同步校验并拒绝", False, "未抛异常")
        except publisher.PublishPreflightError:
            check("异步入口同步校验并拒绝", True)
    finally:
        publisher._has_playwright = real


def test_semi_publish_not_success() -> None:
    pid = add_platform("p_semi", "半自动平台", editor_url="")
    did = add_draft(pid, add_account(pid, "账号"))
    real_clip = publisher.set_html_clipboard
    publisher.set_html_clipboard = lambda html, plain: True   # 不污染真实剪贴板
    try:
        res = publisher.publish_one(did, mode="semi")
    finally:
        publisher.set_html_clipboard = real_clip
    check("半自动发布返回 manual", res.get("status") == "manual", json.dumps(res, ensure_ascii=False))
    check("半自动发布不把草稿标为已发布", draft_status(did) == "approved", draft_status(did))
    rec = last_record(did)
    check("半自动发布记录 error_code=manual", rec.get("error_code") == "manual", str(rec.get("error_code")))
    check("半自动发布记录未标记 verified", not rec.get("verified"), str(rec.get("verified")))


def test_fallback_single_line_keeps_body() -> None:
    """无大模型兜底：单行素材不能被整段当成标题，导致正文被切空。"""
    pid = add_platform("p_fallback", "兜底平台")
    art_id = draft_service.create_article("", "只有一行素材内容，用来验证兜底不会生成空稿", [])
    drafts = draft_service.generate_drafts(art_id, [{"platform_id": pid, "account_id": None}], use_llm=False)
    check("兜底生成返回 1 篇", len(drafts) == 1, str(len(drafts)))
    d = drafts[0]
    check("兜底生成的正文不为空", bool((d.get("body_md") or "").strip()), repr(d.get("body_md")))
    check("兜底生成的标题不为空", bool((d.get("title") or "").strip()), repr(d.get("title")))


def test_empty_body_blocked() -> None:
    pid = add_platform("p_empty", "空稿平台")
    did = add_draft(pid, add_account(pid, "账号"), title="空稿")
    with get_db() as conn:
        conn.execute("UPDATE drafts SET body_md='', body_html='' WHERE id=?", (did,))
    pre = publisher.preflight([did], "auto")
    check("正文为空时阻断发布",
          not pre["ok"] and any(b["code"] == "empty_body" for b in pre["blockers"]),
          json.dumps(pre, ensure_ascii=False))
    try:
        publisher.publish_one(did, mode="auto")
        check("空正文 publish_one 抛 PublishPreflightError", False, "未抛异常")
    except publisher.PublishPreflightError:
        check("空正文 publish_one 抛 PublishPreflightError", True)
    check("空正文校验失败不占用草稿状态", draft_status(did) == "approved", draft_status(did))


def main() -> int:
    init_db()
    # 让发布路径不真正启动浏览器：只验证绑定与前置校验逻辑
    real_start = publisher.start_publish_async
    publisher.start_publish_async = lambda ids, headless=None, mode=None, force=False: {
        "job_id": "stub", "total": len(ids), "mode": mode or "auto", "warnings": []
    }
    try:
        test_detail_unbound_is_none()
        test_bind_change_and_unbind()
        test_publish_autobind_single()
        test_publish_multiple_accounts_blocked()
        test_batch_reports_unbound()
    finally:
        publisher.start_publish_async = real_start

    test_preflight()
    test_fallback_single_line_keeps_body()
    test_empty_body_blocked()
    test_auto_without_playwright_keeps_status()
    test_semi_publish_not_success()

    print()
    print(f"通过 {len(PASSED)} 项，失败 {len(FAILED)} 项")
    for f in FAILED:
        print("  !", f)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
