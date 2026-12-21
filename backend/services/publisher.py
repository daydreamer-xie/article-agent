"""发布引擎：Playwright 步骤化自动发布 + 半自动发布兜底。

设计要点
- 平台差异全部收敛为「步骤 DSL + 选择器配置」，新增平台无需改代码；
- 复用系统 Edge（channel=msedge），避免下载 Chromium，安装体积与时间更经济；
- 每个账号独立浏览器配置目录，扫码登录一次即可长期复用；
- Playwright 未安装或页面结构变化时，自动降级为「半自动发布」：导出发布包 + 富文本复制到剪贴板 + 打开编辑器。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import CDP_URL, EXPORT_DIR, LOGS_DIR, PROFILES_DIR, read_settings
from ..db import get_db, now, row_to_dict
from .win_clipboard import set_html_clipboard

_has_playwright = importlib.util.find_spec("playwright") is not None
_publish_lock = threading.Lock()
_active_jobs: dict[str, dict] = {}

# 同一账号的浏览器配置目录不能被并发打开，按账号串行；不同账号可并行。
_account_locks: dict[int, threading.Lock] = {}
_account_locks_guard = threading.Lock()

# 未配置显式断言时，用这些文案做兜底判定（命中即认为发布动作被平台接受）
DEFAULT_SUCCESS_KEYWORDS = [
    "发布成功", "发表成功", "提交成功", "发布完成", "已发布", "已提交", "审核中",
]


class PublishBusy(RuntimeError):
    """同一草稿已有发布任务在执行。"""


class PublishVerifyError(RuntimeError):
    """发布结果校验未通过（页面未出现预期成功特征）。"""


class PublishPreflightError(RuntimeError):
    """发布前置条件未满足（自动化组件缺失、平台未配置发布步骤等）。

    该异常在「尚未占用草稿状态」时抛出，因此不会把草稿卡在「发布中」。
    """


def _lock_for(account_id: int) -> threading.Lock:
    with _account_locks_guard:
        return _account_locks.setdefault(int(account_id), threading.Lock())


def playwright_available() -> bool:
    return _has_playwright


# ------------------------------------------------------------------ 前置校验
#
# 半自动模式与自动模式是两种完全不同的行为：前者只导出发布包并打开编辑器，
# 由人工粘贴提交；后者由浏览器自动填表并点击发布。历史上缺少显式校验时，
# 自动模式在组件缺失的情况下会静默降级为半自动，用户看到「发布完成」却
# 没有任何文章上线。这里把「能不能自动发布」前置成一份可读的检查清单。

def preflight(draft_ids: list[int] | None = None, mode: str | None = None) -> dict:
    """检查发布前置条件，返回 {ok, mode, blockers[], warnings[]}。

    blockers 存在即表示当前请求无法执行，调用方应直接拒绝并展示原因；
    warnings 只作提示，不阻断。
    """
    s = read_settings()
    mode = mode or s.get("publish_mode") or "auto"
    blockers: list[dict] = []
    warnings: list[dict] = []

    if mode == "semi":
        warnings.append({
            "code": "semi_mode",
            "message": "当前为半自动模式：系统只导出发布包、把富文本写入剪贴板并打开编辑器，"
                       "不会自动提交，需要人工粘贴后手动点击发布。",
            "fix": "switch_to_auto",
        })
    elif not _has_playwright:
        blockers.append({
            "code": "no_playwright",
            "message": "自动发布需要 Playwright 自动化组件，当前运行环境未检测到。"
                       "请在项目目录双击 install_automation.bat 安装后重启程序，"
                       "或临时切换到半自动模式。",
            "fix": "install_automation",
        })

    if CDP_URL:
        warnings.append({
            "code": "cdp_mode",
            "message": f"当前通过 CDP（{CDP_URL}）复用 Windows 主机浏览器，"
                       "登录态由主机维护；扫码登录请在主机完成，容器内不创建独立 profile。",
            "fix": "",
        })
    elif mode != "semi" and not (s.get("browser_channel") or "").strip():
        warnings.append({
            "code": "bundled_chromium",
            "message": "当前使用 Playwright 内置 Chromium。若未执行 playwright install，"
                       "浏览器将无法启动；建议改为系统 Edge（免下载）。",
            "fix": "use_msedge",
        })

    # ---------- 草稿级检查 ----------
    if draft_ids:
        placeholders = ",".join("?" * len(draft_ids))
        with get_db() as conn:
            rows = conn.execute(
                f"""SELECT d.id, d.title, d.account_id, d.platform_id, d.body_md,
                           p.name AS platform_name, p.steps AS steps,
                           a.status AS account_status, a.name AS account_name
                    FROM drafts d JOIN platforms p ON p.id = d.platform_id
                    LEFT JOIN accounts a ON a.id = d.account_id
                    WHERE d.id IN ({placeholders})""",
                list(draft_ids),
            ).fetchall()
        for r in rows:
            r = row_to_dict(r)          # steps 是 JSON 文本，必须解析后再判断是否为空
            label = f"草稿 #{r['id']}"
            if not (r.get("body_md") or "").strip():
                blockers.append({
                    "code": "empty_body",
                    "draft_id": r["id"],
                    "message": f"{label} 正文为空，发布出去会是一篇空文章，请先补全内容。",
                    "fix": "edit_draft",
                })
            if not r["account_id"]:
                blockers.append({
                    "code": "no_account",
                    "draft_id": r["id"],
                    "message": f"{label} 未绑定发布账号。",
                    "fix": "bind_account",
                })
                continue
            if not (r["steps"] or []):
                blockers.append({
                    "code": "no_steps",
                    "draft_id": r["id"],
                    "message": f"{label} 所属平台「{r['platform_name']}」尚未配置发布步骤，"
                               f"请在「平台管理」中补充。",
                    "fix": "edit_platform",
                })
            if mode != "semi" and r["account_status"] != "online":
                warnings.append({
                    "code": "account_not_online",
                    "draft_id": r["id"],
                    "message": f"{label} 的账号「{r['account_name']}」未标记为在线，"
                               f"若登录态已过期，发布会在等待登录处超时。",
                    "fix": "relogin",
                })

    return {
        "ok": not blockers,
        "mode": mode,
        "playwright": _has_playwright,
        "blockers": blockers,
        "warnings": warnings,
    }


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with (LOGS_DIR / f"publish_{datetime.now():%Y%m}.log").open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


# ------------------------------------------------------------------ 数据准备

def _load(draft_id: int) -> tuple[dict, dict, dict, list[dict]]:
    with get_db() as conn:
        draft = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
        if not draft:
            raise ValueError("草稿不存在")
        platform = row_to_dict(
            conn.execute("SELECT * FROM platforms WHERE id=?", (draft["platform_id"],)).fetchone()
        )
        account = row_to_dict(
            conn.execute("SELECT * FROM accounts WHERE id=?", (draft.get("account_id"),)).fetchone()
        ) if draft.get("account_id") else {}
        article = row_to_dict(
            conn.execute("SELECT * FROM articles WHERE id=?", (draft.get("article_id"),)).fetchone()
        ) if draft.get("article_id") else {}
    return draft, platform, account, (article.get("images") or [])


def _ctx(draft: dict, images: list[dict]) -> dict:
    paths = [i["path"] for i in images if i.get("path") and Path(i["path"]).exists()][:20]
    return {
        "title": draft.get("title", ""),
        "summary": draft.get("summary", ""),
        "body_html": draft.get("body_html", ""),
        "body_text": re.sub(r"<[^>]+>", "", draft.get("body_html", "")),
        "tags": "、".join(draft.get("tags") or []),
        "images": ",".join(paths),
        "image_first": paths[0] if paths else "",
    }


def _subst(value: str, ctx: dict) -> str:
    if not isinstance(value, str):
        return value
    for k, v in ctx.items():
        value = value.replace("{{" + k + "}}", str(v))
    return value


def _alternatives(selector: str) -> list[str]:
    return [s.strip() for s in (selector or "").split("||") if s.strip()]


# ------------------------------------------------------------------ 浏览器

def _open_context(p, profile_dir: Path, headless: bool) -> tuple[Any, bool]:
    """返回 (浏览器上下文, 是否为 CDP 共享浏览器)。

    CDP 模式连接 Windows 主机上已登录的 Edge，复用其登录态；该上下文由主机持有，
    任务结束只能断开连接，不能关闭共享浏览器。本地模式仍使用独立持久化 profile。
    """
    if CDP_URL:
        browser = p.chromium.connect_over_cdp(CDP_URL)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        _log(f"已通过 CDP 连接远程浏览器：{CDP_URL}")
        return context, True

    profile_dir.mkdir(parents=True, exist_ok=True)
    channel = read_settings().get("browser_channel") or ""
    attempts = [channel] if channel else []
    attempts.append(None)
    last_err: Exception | None = None
    for ch in attempts:
        kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": headless,
            "args": ["--start-maximized", "--disable-blink-features=AutomationControlled"],
            "no_viewport": True,
        }
        if ch:
            kwargs["channel"] = ch
        try:
            return p.chromium.launch_persistent_context(**kwargs), False
        except Exception as e:  # 通道不可用时回退
            last_err = e
            _log(f"浏览器通道 {ch or 'chromium'} 启动失败：{e}")
    raise RuntimeError(f"浏览器启动失败：{last_err}")


def _first_page(context):
    return context.pages[0] if context.pages else context.new_page()


def _set_html(page, selector: str, html: str, frame: bool = False) -> bool:
    js = """(args) => {
        const {sel, html, useFrame} = args;
        let el = document.querySelector(sel);
        if (!el) return false;
        if (useFrame && el.tagName === 'IFRAME') {
            const doc = el.contentDocument || el.contentWindow.document;
            if (!doc) return false;
            doc.body.innerHTML = html;
            doc.body.dispatchEvent(new Event('input', {bubbles: true}));
            return true;
        }
        el.innerHTML = html;
        el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: ''}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        return true;
    }"""
    return bool(page.evaluate(js, {"sel": selector, "html": html, "useFrame": frame}))


def _paste_html(page, selector: str, html: str, plain: str) -> bool:
    el = page.query_selector(selector)
    if not el:
        return False
    el.click()
    set_html_clipboard(html, plain)
    time.sleep(0.4)
    page.keyboard.press("Control+V")
    time.sleep(0.6)
    return True


def _wait_text(page, text: str, timeout_ms: int, selector: str = "") -> bool:
    """轮询等待页面出现指定文本，返回是否命中。"""
    deadline = time.time() + max(timeout_ms, 1000) / 1000
    while time.time() < deadline:
        try:
            content = page.inner_text(selector) if selector else page.inner_text("body")
        except Exception:
            content = ""
        if text and text in content:
            return True
        time.sleep(0.5)
    return False


def _wait_url(page, fragment: str, timeout_ms: int) -> bool:
    deadline = time.time() + max(timeout_ms, 1000) / 1000
    while time.time() < deadline:
        try:
            if fragment.lower() in (page.url or "").lower():
                return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def _live_pages(context) -> list:
    try:
        return [p for p in context.pages if not p.is_closed()]
    except Exception:
        return []


def _run_steps(page, steps: list[dict], ctx: dict, shots_dir: Path, context=None):
    """执行步骤 DSL，返回 (日志, 是否执行过显式成功断言, 最终所在页面)。

    注意：多个平台（微信公众号、百家号等）点击「新建」会在新标签页打开编辑器。
    若后续步骤仍在旧页面上执行，必然找不到标题框。这里在每次 click 之后自动
    跟进新开的标签页，把平台差异收敛在引擎内，而不是让每个平台配置去猜。
    """
    logs: list[str] = []
    asserted = False
    for idx, step in enumerate(steps, 1):
        action = step.get("action")
        name = step.get("name") or action
        timeout = int(step.get("timeout") or 30000)
        optional = bool(step.get("optional"))
        try:
            if action == "goto":
                page.goto(_subst(step.get("url", ""), ctx), wait_until="domcontentloaded", timeout=max(timeout, 60000))
            elif action == "switch_tab":
                # 显式切换：index 为负数表示从末尾数（-1 = 最新打开的标签页）
                pages = _live_pages(context) if context else [page]
                if not pages:
                    raise RuntimeError("没有可用标签页")
                target = pages[int(step.get("index") or -1)]
                target.wait_for_load_state("domcontentloaded")
                page = target
                logs.append(f"✓ {idx}. {name}（已切换：{page.url[:80]}）")
                continue
            elif action == "wait_selector":
                found = False
                for sel in _alternatives(step.get("selector", "")):
                    try:
                        page.wait_for_selector(sel, timeout=timeout, state="visible")
                        found = True
                        break
                    except Exception:
                        continue
                if not found:
                    raise RuntimeError(f"未找到元素：{step.get('selector')}")
            elif action == "expect_selector":
                asserted = True
                found = False
                for sel in _alternatives(step.get("selector", "")):
                    try:
                        page.wait_for_selector(sel, timeout=timeout, state="visible")
                        found = True
                        break
                    except Exception:
                        continue
                if not found:
                    raise PublishVerifyError(f"发布结果校验未通过：未出现元素 {step.get('selector')}")
            elif action == "expect_text":
                asserted = True
                text = _subst(step.get("text") or step.get("value") or "", ctx)
                if not _wait_text(page, text, timeout, step.get("selector") or ""):
                    raise PublishVerifyError(f"发布结果校验未通过：页面未出现「{text[:40]}」")
            elif action == "expect_url":
                asserted = True
                frag = _subst(step.get("value") or step.get("url") or "", ctx)
                if not _wait_url(page, frag, timeout):
                    raise PublishVerifyError(f"发布结果校验未通过：地址未包含「{frag[:60]}」")
            elif action == "click":
                clicked = False
                pages_before = len(_live_pages(context)) if context else 0
                if step.get("selector"):
                    for sel in _alternatives(step["selector"]):
                        try:
                            page.click(sel, timeout=timeout)
                            clicked = True
                            break
                        except Exception:
                            continue
                if not clicked and step.get("text"):
                    page.get_by_text(step["text"], exact=False).first.click(timeout=timeout)
                    clicked = True
                if not clicked:
                    raise RuntimeError(f"无法点击：{step.get('selector') or step.get('text')}")
                # 点击后若平台新开了标签页（新建图文/编辑器），后续步骤必须跟过去
                if context and step.get("follow_tab", True):
                    for _ in range(12):
                        pages_now = _live_pages(context)
                        if len(pages_now) > pages_before:
                            page = pages_now[-1]
                            try:
                                page.wait_for_load_state("domcontentloaded", timeout=15000)
                            except Exception:
                                pass
                            logs.append(f"  ↪ 新标签页：{page.url[:80]}")
                            break
                        time.sleep(0.3)
            elif action == "fill":
                value = _subst(step.get("value", ""), ctx)
                filled = False
                for sel in _alternatives(step.get("selector", "")):
                    try:
                        page.fill(sel, value, timeout=timeout)
                        filled = True
                        break
                    except Exception:
                        continue
                if not filled:
                    raise RuntimeError(f"无法填写：{step.get('selector')}")
            elif action == "set_html":
                html = _subst(step.get("value", ""), ctx)
                ok = False
                for sel in _alternatives(step.get("selector", "")):
                    try:
                        if _set_html(page, sel, html, bool(step.get("frame"))):
                            ok = True
                            break
                    except Exception:
                        continue
                if not ok:
                    raise RuntimeError("正文写入失败")
            elif action == "paste_html":
                html = _subst(step.get("value", ""), ctx)
                ok = False
                for sel in _alternatives(step.get("selector", "")):
                    try:
                        if _paste_html(page, sel, html, ctx.get("body_text", "")):
                            ok = True
                            break
                    except Exception:
                        continue
                if not ok:
                    raise RuntimeError("粘贴正文失败")
            elif action == "upload":
                paths = [p for p in _subst(step.get("value", ""), ctx).split(",") if p.strip()]
                if paths:
                    for sel in _alternatives(step.get("selector", "")):
                        try:
                            page.set_input_files(sel, paths, timeout=timeout)
                            break
                        except Exception:
                            continue
            elif action == "press":
                page.keyboard.press(step.get("key", "Enter"))
            elif action == "sleep":
                time.sleep(int(step.get("ms") or 1000) / 1000)
            elif action == "screenshot":
                page.screenshot(path=str(shots_dir / f"{idx}_{name}.png"))
            logs.append(f"✓ {idx}. {name}")
        except Exception as e:
            if optional:
                logs.append(f"· {idx}. {name} 跳过（{str(e)[:80]}）")
                continue
            try:
                page.screenshot(path=str(shots_dir / f"fail_{idx}_{name}.png"))
            except Exception:
                pass
            logs.append(f"✗ {idx}. {name} 失败：{str(e)[:160]}")
            try:
                e.logs = logs  # 供上层记录部分步骤日志
            except Exception:
                pass
            raise
    return logs, asserted, page


# ------------------------------------------------------------------ 自动发布

def _implicit_verify(page, platform: dict, timeout_ms: int = 8000) -> tuple[bool, str]:
    """未配置显式断言时，用成功文案 / URL 特征做兜底判定。"""
    rules = platform.get("rules") or {}
    keywords = [k for k in (rules.get("success_keywords") or DEFAULT_SUCCESS_KEYWORDS) if k]
    url_hints = [u for u in (rules.get("success_url_contains") or []) if u]
    if not keywords and not url_hints:
        return False, ""
    timeout_ms = int(rules.get("success_timeout_ms") or timeout_ms)
    deadline = time.time() + max(timeout_ms, 1000) / 1000
    while time.time() < deadline:
        try:
            url = page.url or ""
            body = page.inner_text("body")
        except Exception:
            url, body = "", ""
        for hint in url_hints:
            if hint.lower() in url.lower():
                return True, f"地址包含 {hint}"
        for kw in keywords:
            if kw in body:
                return True, kw
        time.sleep(0.6)
    return False, ""


def _classify_error(error: str) -> str:
    """把异常文本归到可操作的错误类型，供界面提示与统计使用。"""
    e = (error or "").lower()
    if "playwright" in e or "自动化组件" in e:
        return "no_playwright"
    if "校验" in e:
        return "verify_failed"
    if any(k in e for k in ("登录", "login", "扫码", "未登录")):
        return "login_expired"
    if any(k in e for k in ("net::", "err_", "连接", "网络", "timeout", "超时", "无法访问")):
        return "network"
    if any(k in e for k in ("未找到元素", "无法点击", "无法填写", "正文写入失败", "粘贴正文失败", "selector")):
        return "selector_changed"
    if any(k in e for k in ("上限", "违规", "敏感", "不能为空", "不符合", "限制")):
        return "platform_reject"
    return "unknown"


def _finish(record_id: int, draft_id: int, account_id: int | None, *, status: str, draft_status: str,
            url: str, error: str, error_code: str, verified: bool, logs: list[str],
            shots_dir: Path) -> dict:
    with get_db() as conn:
        conn.execute(
            """UPDATE publish_records SET status=?,url=?,error=?,error_code=?,verified=?,logs=?,
               attempts=1,finished_at=? WHERE id=?""",
            (status, url, error, error_code, 1 if verified else 0,
             json.dumps(logs, ensure_ascii=False), now(), record_id),
        )
        conn.execute(
            "UPDATE drafts SET status=?, published_at=?, updated_at=? WHERE id=?",
            (draft_status, now() if draft_status == "published" else None, now(), draft_id),
        )
        if account_id and status == "success":
            conn.execute("UPDATE accounts SET status='online', last_login_at=? WHERE id=?",
                         (now(), account_id))
        elif account_id and error_code == "login_expired":
            # 只有明确是登录失效时才改账号状态，其他失败保留原状态
            conn.execute("UPDATE accounts SET status='offline' WHERE id=?", (account_id,))
    return {
        "draft_id": draft_id, "status": status, "url": url, "error": error,
        "error_code": error_code, "verified": bool(verified),
        "logs": logs, "screenshot_dir": str(shots_dir),
    }


def publish_one(draft_id: int, headless: bool | None = None, mode: str | None = None,
                force: bool = False) -> dict:
    settings = read_settings()
    draft, platform, account, images = _load(draft_id)
    if not platform:
        raise ValueError("平台配置缺失")
    if not account:
        raise ValueError("草稿未绑定发布账号，请先在草稿中选择账号")
    if not (draft.get("body_md") or "").strip():
        raise PublishPreflightError("该草稿正文为空，发布出去会是一篇空文章。请先补全正文再发布。")

    mode = mode or settings.get("publish_mode") or "auto"
    headless = bool(settings.get("publish_headless")) if headless is None else headless

    # 自动模式的前置条件必须在「占用草稿状态」之前校验，否则失败会把草稿卡在发布中
    if mode != "semi":
        if not _has_playwright:
            raise PublishPreflightError(
                "自动发布需要 Playwright 自动化组件，当前运行环境未检测到。"
                "请在项目目录双击 install_automation.bat 安装后重启程序，"
                "或将发布模式切换为「半自动」。"
            )
        if not (platform.get("steps") or []):
            raise PublishPreflightError(
                f"平台「{platform.get('name')}」尚未配置发布步骤，无法自动发布。"
                f"请在「平台管理」中补充步骤，或切换为半自动模式。"
            )

    # 同一账号的浏览器配置目录不能并发打开
    with _lock_for(account["id"]):
        return _publish_locked(draft_id, draft, platform, account, images, mode, headless, force)


def _publish_locked(draft_id: int, draft: dict, platform: dict, account: dict,
                    images: list[dict], mode: str, headless: bool, force: bool = False) -> dict:
    # 原子抢占状态：连点或重复投递时只有一个任务能进入；已发布稿件需显式 force
    allowed = "'approved','failed','unverified'" + (",'published'" if force else "")
    with get_db() as conn:
        claimed = conn.execute(
            f"""UPDATE drafts SET status='publishing', updated_at=?
               WHERE id=? AND status IN ({allowed})""",
            (now(), draft_id),
        ).rowcount
        if not claimed:
            row = conn.execute("SELECT status FROM drafts WHERE id=?", (draft_id,)).fetchone()
            state = row["status"] if row else "unknown"
            raise PublishBusy(f"该草稿当前状态为「{state}」，不能重复发起发布")
        cur = conn.execute(
            """INSERT INTO publish_records (draft_id,account_id,platform_key,status,attempts,started_at)
               VALUES (?,?,?,?,?,?)""",
            (draft_id, account["id"], platform["key"], "running", 0, now()),
        )
        record_id = int(cur.lastrowid)

    shots_dir = LOGS_DIR / f"publish_{draft_id}_{datetime.now():%Y%m%d_%H%M%S}"
    shots_dir.mkdir(parents=True, exist_ok=True)
    ctx = _ctx(draft, images)

    if mode == "semi":
        try:
            return _semi_auto(draft, platform, images, ctx, record_id, reason="半自动模式")
        except Exception as e:
            _log(f"半自动发布失败 draft={draft_id}: {e}")
            return _finish(record_id, draft_id, account["id"], status="failed", draft_status="failed",
                           url="", error=f"半自动发布失败：{e}", error_code="unknown",
                           verified=False, logs=[], shots_dir=shots_dir)

    try:
        from playwright.sync_api import sync_playwright  # 延迟导入
    except Exception as e:  # 依赖损坏时明确失败，不伪装成「半自动成功」
        _log(f"Playwright 导入失败 draft={draft_id}: {e}")
        return _finish(record_id, draft_id, account["id"], status="failed", draft_status="failed",
                       url="", error=f"自动化组件不可用：{e}。请运行 install_automation.bat 安装后重试",
                       error_code="no_playwright", verified=False, logs=[], shots_dir=shots_dir)

    profile_dir = PROFILES_DIR / f"account_{account['id']}"
    logs: list[str] = []
    url = ""
    error = ""
    error_code = ""
    verified = False
    context = None
    remote = False
    try:
        with sync_playwright() as p:
            context, remote = _open_context(p, profile_dir, headless)
            # CDP 共享浏览器里已有用户标签页，必须新建独立页面，避免接管用户窗口。
            page = context.new_page() if remote else _first_page(context)
            page.on("dialog", lambda d: d.accept())
            steps = platform.get("steps") or []
            if not steps:
                raise RuntimeError("该平台尚未配置发布步骤，请在「平台管理」中补充")
            logs, asserted, page = _run_steps(page, steps, ctx, shots_dir, context)
            if asserted:
                verified = True
            else:
                verified, evidence = _implicit_verify(page, platform)
                logs.append(f"✓ 自动校验：命中「{evidence}」" if verified
                            else "· 未检测到明确的成功提示，标记为待确认")
            url = page.url
            time.sleep(1)
            try:
                page.screenshot(path=str(shots_dir / "final.png"))
            except Exception:
                pass
            if not headless:
                time.sleep(1.5)
    except PublishVerifyError as e:
        error = str(e)[:500]
        error_code = "verify_failed"
        logs = getattr(e, "logs", logs)
        _log(f"发布校验未通过 draft={draft_id}: {error}")
    except Exception as e:
        error = str(e)[:500]
        error_code = _classify_error(error)
        logs = getattr(e, "logs", logs)
        _log(f"发布失败 draft={draft_id} [{error_code}]: {error}\n{traceback.format_exc()}")
    finally:
        # CDP 上下文属于主机浏览器，不能关闭；本地上下文必须关闭以释放 profile 锁。
        if context is not None and not remote:
            try:
                context.close()
            except Exception:
                pass

    if error:
        status, draft_status = "failed", "failed"
    elif verified:
        status, draft_status = "success", "published"
    else:
        # 步骤跑完但没有任何成功证据：不谎报成功，交给人工确认
        status, draft_status = "unknown", "unverified"

    return _finish(record_id, draft_id, account["id"], status=status, draft_status=draft_status,
                   url=url, error=error, error_code=error_code, verified=verified,
                   logs=logs, shots_dir=shots_dir)


def recover_stale() -> dict:
    """启动时修复上次进程中断留下的中间态，避免草稿永久卡在「发布中」。"""
    with get_db() as conn:
        n1 = conn.execute(
            "UPDATE drafts SET status='unverified', updated_at=? WHERE status='publishing'", (now(),)
        ).rowcount
        n2 = conn.execute(
            """UPDATE publish_records SET status='failed', error_code='interrupted',
               error=?, finished_at=? WHERE status IN ('queued','running')""",
            ("程序上次运行时中断，发布结果未知，请在平台上确认后标记", now()),
        ).rowcount
    if n1 or n2:
        _log(f"启动修复：{n1} 篇草稿转为待确认，{n2} 条发布记录标记为中断")
    return {"drafts": n1, "records": n2}


def _absolutize(html: str, images: list[dict]) -> str:
    for img in images:
        p = Path(img.get("path", ""))
        if p.exists():
            html = html.replace(f'src="{img.get("url", "")}"', f'src="{p.as_uri()}"')
    return html


def _semi_auto(draft: dict, platform: dict, images: list[dict], ctx: dict,
               record_id: int, reason: str) -> dict:
    """导出发布包 + 富文本入剪贴板 + 打开平台编辑器，人工粘贴后发布。"""
    folder = EXPORT_DIR / f"draft_{draft['id']}_{datetime.now():%Y%m%d_%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    img_dir = folder / "images"
    img_dir.mkdir(exist_ok=True)
    for img in images:
        src = Path(img.get("path", ""))
        if src.exists():
            shutil.copy2(src, img_dir / src.name)

    html = _absolutize(draft.get("body_html", ""), images)
    page_html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>{draft['title']}</title><style>
body{{max-width:760px;margin:40px auto;padding:0 20px;font:16px/1.85 -apple-system,"Microsoft YaHei",sans-serif;color:#222}}
h1{{font-size:24px;line-height:1.4}} h2{{font-size:19px;margin-top:28px}} img{{max-width:100%;border-radius:6px}}
blockquote{{border-left:3px solid #ddd;margin:0;padding-left:14px;color:#666}}
</style></head><body><h1>{draft['title']}</h1>{html}</body></html>"""
    (folder / "article.html").write_text(page_html, "utf-8")
    (folder / "发布信息.txt").write_text(
        f"标题：{draft['title']}\n摘要：{draft.get('summary','')}\n标签：{ctx.get('tags','')}\n"
        f"平台：{platform['name']}\n编辑器：{platform.get('editor_url','')}\n",
        "utf-8",
    )
    (folder / "meta.json").write_text(json.dumps({
        "draft_id": draft["id"], "title": draft["title"], "summary": draft.get("summary"),
        "tags": draft.get("tags"), "platform": platform["key"], "images": [i.get("file") for i in images],
    }, ensure_ascii=False, indent=2), "utf-8")

    copied = set_html_clipboard(html, ctx.get("body_text", ""))
    opened = False
    try:
        if platform.get("editor_url"):
            os.startfile(platform["editor_url"])  # type: ignore[attr-defined]
            opened = True
    except Exception:
        pass

    msg = (f"{reason}：正文已{'复制到剪贴板' if copied else '导出为 HTML'}，"
           f"{'并已打开平台编辑器' if opened else '请手动打开编辑器'}。"
           f"发布包位置：{folder}")
    with get_db() as conn:
        conn.execute(
            """UPDATE publish_records SET status='manual',error=?,error_code='manual',verified=0,
               logs=?,attempts=1,finished_at=? WHERE id=?""",
            (msg, json.dumps([msg], ensure_ascii=False), now(), record_id),
        )
        conn.execute("UPDATE drafts SET status='approved', updated_at=? WHERE id=?", (now(), draft["id"]))
    _log(f"半自动发布 draft={draft['id']} -> {folder}")
    return {"draft_id": draft["id"], "status": "manual", "message": msg,
            "export_dir": str(folder), "clipboard": copied, "opened": opened}


# ------------------------------------------------------------------ 批量与异步

def publish_batch(draft_ids: list[int], headless: bool | None = None,
                  mode: str | None = None, job_id: str = "", force: bool = False) -> dict:
    interval = float(read_settings().get("publish_interval_sec") or 5)
    results = []
    for i, did in enumerate(draft_ids):
        if job_id:
            _active_jobs.setdefault(job_id, {})["progress"] = {
                "current": i + 1, "total": len(draft_ids), "draft_id": did
            }
        try:
            results.append(publish_one(did, headless=headless, mode=mode, force=force))
        except PublishBusy as e:
            # 该稿件已有任务在跑，跳过而不是标为失败
            results.append({"draft_id": did, "status": "skipped", "error": str(e)})
        except PublishPreflightError as e:
            # 环境级前置条件不满足：保持原状态，避免把「组件缺失」记成「发布失败」
            results.append({"draft_id": did, "status": "skipped", "error": str(e)})
        except Exception as e:
            _log(f"批量发布异常 draft={did}: {e}")
            with get_db() as conn:
                conn.execute("UPDATE drafts SET status='failed', updated_at=? WHERE id=?", (now(), did))
            results.append({"draft_id": did, "status": "failed", "error": str(e)})
        if i < len(draft_ids) - 1:
            time.sleep(interval)
    if job_id:
        _active_jobs[job_id]["done"] = True
    return {"results": results}


def start_publish_async(draft_ids: list[int], headless: bool | None = None,
                        mode: str | None = None, force: bool = False) -> dict:
    """启动异步发布任务。

    前置校验同步执行：条件不满足时直接抛 PublishPreflightError，
    调用方可以立刻把原因返回给界面，而不是让用户在发布记录里猜。
    """
    check = preflight(draft_ids, mode)
    if not check["ok"]:
        raise PublishPreflightError("；".join(b["message"] for b in check["blockers"]))

    job_id = f"job_{int(time.time() * 1000)}"
    _active_jobs[job_id] = {"done": False, "progress": {"current": 0, "total": len(draft_ids)},
                            "mode": check["mode"]}
    t = threading.Thread(target=publish_batch, args=(draft_ids, headless, mode, job_id, force), daemon=True)
    t.start()
    return {"job_id": job_id, "total": len(draft_ids), "mode": check["mode"],
            "warnings": check["warnings"]}


def job_status(job_id: str) -> dict:
    return _active_jobs.get(job_id, {"done": True, "progress": {}, "unknown": True})


# ------------------------------------------------------------------ 扫码登录

# 未登录页面的通用特征（URL 片段）。命中即判定「未登录」，用于否决误判。
DEFAULT_LOGIN_FAIL_URLS = [
    "/login", "login?", "signin", "sign_in", "/signin", "passport", "logon", "sso", "auth/",
]
# 未登录页面常见的二维码/登录容器（仅在平台未配置时兜底使用）
DEFAULT_LOGIN_FAIL_SELECTORS = ["img.qrcode", ".qrcode-img", ".login-qrcode", ".login__type__container"]


def _login_cfg(platform: dict) -> dict:
    """读取平台登录检测配置（存放在 platform.rules.login_check 中）。

    支持字段：
      success_url_contains  登录成功后 URL 必含的片段（配置后为强判定，优先于选择器）
      success_selectors     登录成功后才会出现的元素
      fail_url_contains     未登录页面 URL 片段，命中即否决
      fail_selectors        未登录页面元素，命中即否决
    """
    rules = platform.get("rules") or {}
    cfg = rules.get("login_check") or {}
    return {
        "success_url_contains": [s for s in (cfg.get("success_url_contains") or []) if s],
        "success_selectors": [s for s in (cfg.get("success_selectors") or []) if s],
        "fail_url_contains": [s for s in (cfg.get("fail_url_contains") or DEFAULT_LOGIN_FAIL_URLS) if s],
        "fail_selectors": [s for s in (cfg.get("fail_selectors") or DEFAULT_LOGIN_FAIL_SELECTORS) if s],
    }


def _match_any(page, selectors: list[str]) -> bool:
    for group in selectors:
        for sel in _alternatives(group):
            try:
                if page.query_selector(sel):
                    return True
            except Exception:
                continue
    return False


def _login_state(page, cfg: dict, fallback_sel: str) -> str:
    """返回 'in'（已登录）/ 'out'（未登录）。

    先看否决条件，再看成功条件，避免「登录页上也存在的编辑器元素」造成误判。
    """
    try:
        url = (page.url or "").lower()
    except Exception:
        return "out"

    for hint in cfg["fail_url_contains"]:
        if hint.lower() in url:
            return "out"
    if cfg["fail_selectors"] and _match_any(page, cfg["fail_selectors"]):
        return "out"

    if cfg["success_url_contains"]:
        if not any(h.lower() in url for h in cfg["success_url_contains"]):
            return "out"
        # URL 命中后，若配置了成功选择器则要求同时存在
        if cfg["success_selectors"] and not _match_any(page, cfg["success_selectors"]):
            return "out"
        return "in"

    sels = cfg["success_selectors"] or ([fallback_sel] if fallback_sel else [])
    if sels and _match_any(page, sels):
        return "in"
    return "out"


def _live_page(context):
    """取当前活动页（登录过程中可能跳转或新开标签页）。"""
    pages = [pg for pg in context.pages if not pg.is_closed()]
    return pages[-1] if pages else None


def _login_worker(account_id: int) -> None:
    with get_db() as conn:
        account = row_to_dict(conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone())
        platform = row_to_dict(
            conn.execute("SELECT * FROM platforms WHERE id=?", (account["platform_id"],)).fetchone()
        ) if account else {}
    if not account or not platform:
        return

    profile_dir = PROFILES_DIR / f"account_{account_id}"
    steps = platform.get("steps") or []
    fallback_sel = ""
    for st in steps:
        if st.get("action") == "wait_selector" and st.get("selector"):
            fallback_sel = st["selector"]
            break
    cfg = _login_cfg(platform)

    with get_db() as conn:
        conn.execute("UPDATE accounts SET status='logging_in' WHERE id=?", (account_id,))

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            context, remote = _open_context(p, profile_dir, headless=False)
            # CDP 模式下共享浏览器里可能有用户的其他标签页，只操作新建页面。
            page = context.new_page() if remote else _first_page(context)
            try:
                target_url = platform.get("login_url") or platform.get("editor_url") or "about:blank"
                page.goto(target_url, wait_until="domcontentloaded", timeout=90000)

                ok = False
                closed_by_user = False
                hits = 0
                deadline = time.time() + 420          # 最多等待 7 分钟扫码
                while time.time() < deadline:
                    cur = page if remote else _live_page(context)
                    if cur is None:
                        closed_by_user = True
                        break
                    state = _login_state(cur, cfg, fallback_sel)
                    if state == "in":
                        hits += 1
                        # 连续两次确认，避免页面跳转瞬间的误判
                        if hits >= 2:
                            ok = True
                            break
                    else:
                        hits = 0
                    time.sleep(3)

                if closed_by_user:
                    _log(f"登录窗口被手动关闭 account={account_id}")
                    with get_db() as conn:
                        conn.execute("UPDATE accounts SET status='offline' WHERE id=?", (account_id,))
                    return

                with get_db() as conn:
                    conn.execute(
                        "UPDATE accounts SET status=?, last_login_at=? WHERE id=?",
                        ("online" if ok else "offline", now() if ok else None, account_id),
                    )
                _log(f"登录检测 account={account_id} ok={ok} url={getattr(page, 'url', '')}")
                time.sleep(3 if ok else 0.5)
            finally:
                if remote:
                    try:
                        page.close()              # 只关自己的标签，不关闭主机浏览器
                    except Exception:
                        pass
                else:
                    try:
                        context.close()
                    except Exception:
                        pass
    except Exception as e:
        _log(f"登录流程异常 account={account_id}: {e}")
        with get_db() as conn:
            conn.execute("UPDATE accounts SET status='offline' WHERE id=?", (account_id,))


def start_login(account_id: int) -> dict:
    if not _has_playwright:
        return {"ok": False, "message": "未安装 Playwright 自动化组件，请运行 install_automation.bat 安装。"}
    t = threading.Thread(target=_login_worker, args=(account_id,), daemon=True)
    t.start()
    if CDP_URL:
        return {
            "ok": True,
            "message": "已通过 CDP 在主机浏览器打开登录页，请在主机窗口扫码；"
                       "程序检测到登录后自动更新账号状态。",
        }
    return {
        "ok": True,
        "message": "已打开登录窗口，请扫码登录。识别到登录成功后窗口会自动关闭，无需手动操作。",
    }
