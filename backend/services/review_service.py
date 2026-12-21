"""审核引擎：人工 → 混合（大模型预审+人工确认）→ 纯大模型自动发布。

升级判定基于「人工审核修改率」：
    修改率 = 窗口内人工审核中发生实质修改的篇数 / 窗口内人工审核总篇数
低于阈值且样本量足够时，自动升级到纯大模型审核。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from typing import Any

from ..config import read_settings, write_settings
from ..db import get_db, now, row_to_dict
from . import llm
from .diffutil import build_preference_examples, compute_diff, short_summary
from .textfmt import apply_rules, compliance_scan, html_to_text

STAGES = ("human", "hybrid", "auto")
STAGE_LABEL = {"human": "人工审核", "hybrid": "混合审核", "auto": "大模型自动审核"}


# ------------------------------------------------------------------ 指标

def get_metrics(window_days: int | None = None) -> dict:
    s = read_settings()
    days = int(window_days or s.get("auto_window_days") or 30)
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM review_records WHERE reviewer_type='human' AND created_at>=?",
            (since,),
        ).fetchall()
        total_all = conn.execute(
            "SELECT COUNT(*) c FROM review_records WHERE reviewer_type='human'"
        ).fetchone()["c"]
        llm_total = conn.execute(
            "SELECT COUNT(*) c FROM review_records WHERE reviewer_type='llm' AND created_at>=?", (since,)
        ).fetchone()["c"]

    samples = len(rows)
    edited = 0
    char_total = 0
    char_changed = 0
    for r in rows:
        if r["decision"] == "edit":
            edited += 1
        char_total += int(r["total_chars"] or 0)
        char_changed += int(r["changed_chars"] or 0)
    rate = round(edited / samples, 4) if samples else 0.0
    char_rate = round(char_changed / char_total, 4) if char_total else 0.0

    # 实质修改：改动比例达到下限才算，避免「加个问号」把修改率顶上去
    min_ratio = float(s.get("auto_min_edit_ratio") or 0.01)
    substantive = sum(
        1 for r in rows
        if r["decision"] == "edit" and float(r["edit_ratio"] or 0) >= min_ratio
    )
    sub_rate = round(substantive / samples, 4) if samples else 0.0
    mode = s.get("auto_metrics_mode") or "substantive"
    judge_rate = sub_rate if mode == "substantive" else rate

    stage = s.get("review_stage", "human")
    return {
        "stage": stage,
        "stage_label": STAGE_LABEL.get(stage, stage),
        "window_days": days,
        "samples": samples,
        "edited": edited,
        "edit_rate": rate,
        "edit_rate_pct": round(rate * 100, 2),
        "edit_rate_char": char_rate,
        "edit_rate_char_pct": round(char_rate * 100, 2),
        "substantive": substantive,
        "substantive_rate": sub_rate,
        "substantive_rate_pct": round(sub_rate * 100, 2),
        "judge_rate": judge_rate,
        "judge_rate_pct": round(judge_rate * 100, 2),
        "metrics_mode": mode,
        "min_edit_ratio": min_ratio,
        "total_human_reviews": total_all,
        "llm_reviews_in_window": llm_total,
        "threshold": float(s.get("auto_edit_rate_threshold") or 0.05),
        "min_samples": int(s.get("auto_min_samples") or 10),
        "stage2_after_reviews": int(s.get("stage2_after_reviews") or 20),
        "auto_publish_enabled": bool(s.get("auto_publish_enabled")),
        "score_threshold": int(s.get("auto_llm_score_threshold") or 85),
    }


def log_stage_event(from_stage: str, to_stage: str, reason: str, metrics: dict) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO stage_events (from_stage,to_stage,reason,metrics,created_at) VALUES (?,?,?,?,?)",
            (from_stage, to_stage, reason, json.dumps(metrics, ensure_ascii=False), now()),
        )


def set_stage(stage: str, reason: str = "手动调整", by: str = "user") -> dict:
    if stage not in STAGES:
        raise ValueError("审核阶段不合法")
    cur = read_settings().get("review_stage", "human")
    write_settings({"review_stage": stage})
    log_stage_event(cur, stage, f"{reason}（{by}）", get_metrics())
    return {"stage": stage, "previous": cur}


def maybe_advance() -> dict | None:
    """根据指标自动升级审核阶段，返回升级事件（如有）。"""
    s = read_settings()
    stage = s.get("review_stage", "human")
    m = get_metrics()

    if stage == "human":
        need = int(s.get("stage2_after_reviews") or 20)
        if m["total_human_reviews"] >= need:
            write_settings({"review_stage": "hybrid"})
            log_stage_event("human", "hybrid",
                            f"累计人工审核 {m['total_human_reviews']} 篇，达到混合审核启用阈值 {need} 篇",
                            m)
            return {"from": "human", "to": "hybrid", "metrics": m}

    elif stage == "hybrid":
        if m["samples"] >= m["min_samples"] and m["judge_rate"] < m["threshold"]:
            write_settings({"review_stage": "auto"})
            basis = "实质修改率" if m["metrics_mode"] == "substantive" else "篇级修改率"
            log_stage_event("hybrid", "auto",
                            f"近 {m['window_days']} 天{basis} {m['judge_rate_pct']}% "
                            f"低于阈值 {m['threshold']*100:.0f}%（样本 {m['samples']} 篇），转为纯大模型审核",
                            m)
            return {"from": "hybrid", "to": "auto", "metrics": m}
    return None


# ------------------------------------------------------------------ 大模型审核

def _preference_examples(platform_id: int, limit: int = 8) -> str:
    with get_db() as conn:
        rows = conn.execute(
            """SELECT r.* FROM review_records r
               JOIN drafts d ON d.id = r.draft_id
               WHERE r.reviewer_type='human' AND r.decision='edit' AND d.platform_id=?
               ORDER BY r.id DESC LIMIT ?""",
            (platform_id, limit),
        ).fetchall()
    records = []
    for r in rows:
        d = row_to_dict(r)
        records.append(d)
    return build_preference_examples(records, limit)


def _review_prompt(draft: dict, platform: dict) -> list[dict]:
    rules = platform.get("rules") or {}
    prefs = _preference_examples(draft["platform_id"]) or "（暂无历史人工修改记录）"
    local_issues = compliance_scan(html_to_text(draft["body_html"]))
    issue_text = "\n".join(f"- {i['word']}：{i['reason']}" for i in local_issues) or "无"
    s = read_settings()

    sys = (
        "你是严谨的中文内容审核编辑，负责在发布前审核稿件是否可直接发布。"
        "判断标准：事实与逻辑自洽、平台格式合规、无广告法与内容合规风险、表达质量达标。"
        "只输出合法 JSON。"
    )
    user = f"""【平台】{platform['name']}
【平台规则】标题 {rules.get('title_min', 0)}-{rules.get('title_max', 0)} 字；摘要上限 {rules.get('summary_max', 0)} 字；
标签 {rules.get('tags_min', 0)}-{rules.get('tags_max', 0)} 个；正文上限 {rules.get('body_max_chars', 0)} 字；
外链{"禁止" if rules.get('strip_external_links') else "允许"}。
【平台风格】{rules.get('style_hint', '')}
【历史人工修改偏好（请优先遵循）】
{prefs}
【本地规则扫描命中】
{issue_text}
【附加要求】{s.get('review_prompt_extra') or '无'}

【待审稿件】
标题：{draft['title']}
摘要：{draft['summary']}
标签：{"、".join(draft.get('tags') or [])}
正文（Markdown）：
{draft['body_md']}

请输出 JSON：
{{"decision":"approve 或 revise","score":0-100 的整数,
 "issues":[{{"level":"error|warn|info","field":"title|body|tags|summary","message":"问题描述"}}],
 "revised_title":"如需修改则给出新标题，否则空字符串",
 "revised_summary":"如需修改则给出新摘要，否则空字符串",
 "revised_tags":["如需修改则给出新标签数组，否则空数组"],
 "revised_body_markdown":"如需修改则给出完整修改后正文，否则空字符串",
 "reason":"一句话审核结论"}}
判定原则：存在 error 级问题或分数低于 80 时必须 revise；仅措辞微调且不影响发布时可选 approve。"""
    return [{"role": "system", "content": sys}, {"role": "user", "content": user}]


def _snapshot(d: dict) -> dict:
    return {
        "title": d.get("title", ""),
        "summary": d.get("summary", ""),
        "tags": d.get("tags") or [],
        "body_md": d.get("body_md", ""),
    }


def _apply_revision(draft: dict, data: dict) -> dict:
    title = (data.get("revised_title") or draft["title"]).strip()
    summary = (data.get("revised_summary") or draft["summary"]).strip()
    tags = data.get("revised_tags") or draft.get("tags") or []
    body_md = (data.get("revised_body_markdown") or draft["body_md"]).strip()
    return {"title": title, "summary": summary, "tags": tags, "body_md": body_md}


def resolve_publish_account(draft: dict) -> tuple[int | None, str]:
    """确定发布使用的账号。

    已绑定则直接用；未绑定时仅当该平台只有一个账号才自动绑定，
    多账号场景不猜，交回人工选择，避免发到错误账号。
    """
    if draft.get("account_id"):
        return int(draft["account_id"]), ""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id FROM accounts WHERE platform_id=? ORDER BY id", (draft["platform_id"],)
        ).fetchall()
    if len(rows) == 1:
        return int(rows[0]["id"]), "该平台仅有一个账号，已自动绑定"
    if not rows:
        return None, "该平台还没有添加账号，请先到「账号管理」添加并扫码登录"
    return None, "该平台有多个账号，请先在草稿中选择发布账号"


# 兼容旧调用名
_resolve_publish_account = resolve_publish_account


def llm_review(draft_id: int, auto_publish: bool = True) -> dict:
    with get_db() as conn:
        draft = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
        if not draft:
            raise ValueError("草稿不存在")
        platform = row_to_dict(
            conn.execute("SELECT * FROM platforms WHERE id=?", (draft["platform_id"],)).fetchone()
        )
    if not llm.is_configured():
        raise llm.LLMError("未配置大模型，无法执行大模型审核。请前往「设置」配置 API Key。")

    started = datetime.now()
    try:
        data = llm.chat_json(_review_prompt(draft, platform), temperature=0.2)
    except llm.LLMError:
        raise

    before = _snapshot(draft)
    score = int(data.get("score") or 0)
    decision_raw = (data.get("decision") or "").lower()
    issues = data.get("issues") or []
    has_error = any((i.get("level") == "error") for i in issues if isinstance(i, dict))
    revised = _apply_revision(draft, data)
    changed = compute_diff(before["body_md"], revised["body_md"])
    title_changed = before["title"] != revised["title"]
    decision = "approve" if (decision_raw == "approve" and not has_error) else "edit"
    passed = decision == "approve" and score >= int(read_settings().get("auto_llm_score_threshold") or 85)

    # 记录大模型审核
    after_payload = revised if decision == "edit" else before
    diff_payload = compute_diff(
        before["body_md"], after_payload["body_md"]
    ) if decision == "edit" else compute_diff(before["body_md"], before["body_md"])
    duration = int((datetime.now() - started).total_seconds() * 1000)
    with get_db() as conn:
        conn.execute(
            """INSERT INTO review_records (draft_id,reviewer_type,decision,before_data,after_data,diff,
               changed_chars,total_chars,edit_ratio,score,issues,notes,duration_ms,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (draft_id, "llm", decision,
             json.dumps(before, ensure_ascii=False),
             json.dumps(after_payload, ensure_ascii=False),
             json.dumps(diff_payload["ops"], ensure_ascii=False),
             diff_payload["changed_chars"], diff_payload["total_chars"], diff_payload["edit_ratio"],
             score, json.dumps(issues, ensure_ascii=False),
             data.get("reason", ""), duration, now()),
        )

    stage = read_settings().get("review_stage", "human")
    suggestion = {
        "decision": decision,
        "score": score,
        "issues": issues,
        "reason": data.get("reason", ""),
        "revised": revised if decision == "edit" else None,
        "title_changed": title_changed,
        "summary": short_summary(diff_payload),
        "reviewed_at": now(),
    }

    if stage == "auto" and passed:
        # 纯大模型审核通过：应用修订并标记通过
        with get_db() as conn:
            conn.execute(
                """UPDATE drafts SET title=?,summary=?,tags=?,body_md=?,body_html=?,status='approved',
                   review_stage='auto',score=?,approved_at=?,updated_at=? WHERE id=?""",
                (revised["title"], revised["summary"], json.dumps(revised["tags"], ensure_ascii=False),
                 revised["body_md"], _render(revised, platform),
                 score, now(), now(), draft_id),
            )
        result = {"status": "approved", "auto": True, "suggestion": suggestion}
        if auto_publish and read_settings().get("auto_publish_enabled"):
            account_id, note = resolve_publish_account(draft)
            if account_id:
                if note:
                    with get_db() as conn:
                        conn.execute("UPDATE drafts SET account_id=?, updated_at=? WHERE id=?",
                                     (account_id, now(), draft_id))
                    result["auto_bound_account"] = note
                from .publisher import PublishPreflightError, start_publish_async
                try:
                    start_publish_async([draft_id])
                    result["publishing"] = True
                except PublishPreflightError as e:
                    # 自动化环境未就绪：稿件留在「已通过」，把原因写进 meta 供界面提示
                    meta = draft.get("meta") or {}
                    meta["auto_publish_blocked"] = str(e)
                    with get_db() as conn:
                        conn.execute("UPDATE drafts SET meta=? WHERE id=?",
                                     (json.dumps(meta, ensure_ascii=False), draft_id))
                    result["publish_blocked"] = str(e)
            else:
                # 找不到唯一账号时不硬发：保持「已通过」，把原因留给界面提示
                meta = draft.get("meta") or {}
                meta["auto_publish_blocked"] = note
                with get_db() as conn:
                    conn.execute("UPDATE drafts SET meta=? WHERE id=?",
                                 (json.dumps(meta, ensure_ascii=False), draft_id))
                result["publish_blocked"] = note
        return result

    # 混合阶段或未通过：转人工，保留建议
    with get_db() as conn:
        meta = draft.get("meta") or {}
        meta["llm_review"] = suggestion
        conn.execute(
            "UPDATE drafts SET status='pending_human', review_stage=?, score=?, meta=?, updated_at=? WHERE id=?",
            (stage, score, json.dumps(meta, ensure_ascii=False), now(), draft_id),
        )
    return {"status": "pending_human", "auto": False, "suggestion": suggestion, "passed": passed}


def _render(payload: dict, platform: dict) -> str:
    adjusted = apply_rules(
        payload["title"], payload["body_md"], payload.get("summary", ""),
        payload.get("tags") or [], platform.get("rules") or {},
    )
    return adjusted["body_html"]


# ------------------------------------------------------------------ 人工审核

def human_review(draft_id: int, payload: dict) -> dict:
    with get_db() as conn:
        draft = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
        platform = row_to_dict(
            conn.execute("SELECT * FROM platforms WHERE id=?", (draft["platform_id"],)).fetchone()
        ) if draft else {}
    if not draft:
        raise ValueError("草稿不存在")

    action = payload.get("decision") or "approve"
    before = _snapshot(draft)
    after = {
        "title": (payload.get("title") if payload.get("title") is not None else before["title"]).strip(),
        "summary": (payload.get("summary") if payload.get("summary") is not None else before["summary"]).strip(),
        "tags": payload.get("tags") if payload.get("tags") is not None else before["tags"],
        "body_md": (payload.get("body_md") if payload.get("body_md") is not None else before["body_md"]),
    }
    diff = compute_diff(before["body_md"], after["body_md"])
    changed = (
        diff["changed"]
        or before["title"] != after["title"]
        or before["summary"] != after["summary"]
        or (before["tags"] or []) != (after["tags"] or [])
    )

    if action == "reject":
        final_decision = "reject"
        status = "rejected"
    elif changed:
        final_decision = "edit"
        status = "approved"
    else:
        final_decision = "approve"
        status = "approved"

    adjusted = apply_rules(after["title"], after["body_md"], after["summary"], after["tags"],
                           platform.get("rules") or {})
    with get_db() as conn:
        conn.execute(
            """INSERT INTO review_records (draft_id,reviewer_type,decision,before_data,after_data,diff,
               changed_chars,total_chars,edit_ratio,notes,duration_ms,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (draft_id, "human", final_decision,
             json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False),
             json.dumps(diff["ops"], ensure_ascii=False),
             diff["changed_chars"], diff["total_chars"], diff["edit_ratio"],
             payload.get("notes", ""), int(payload.get("duration_ms") or 0), now()),
        )
        conn.execute(
            """UPDATE drafts SET title=?,summary=?,tags=?,body_md=?,body_html=?,warnings=?,status=?,
               approved_at=?,updated_at=? WHERE id=?""",
            (adjusted["title"], adjusted["summary"], json.dumps(adjusted["tags"], ensure_ascii=False),
             after["body_md"], adjusted["body_html"],
             json.dumps(adjusted["warnings"], ensure_ascii=False),
             status, now() if status == "approved" else None, now(), draft_id),
        )
        meta = draft.get("meta") or {}
        meta["human_review"] = {
            "decision": final_decision, "notes": payload.get("notes", ""),
            "summary": short_summary(diff), "reviewed_at": now(),
        }
        conn.execute("UPDATE drafts SET meta=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), draft_id))

    event = maybe_advance()
    return {
        "decision": final_decision,
        "status": status,
        "edit_ratio": diff["edit_ratio"],
        "diff": diff["ops"],
        "stage_event": event,
        "metrics": get_metrics(),
    }


def accept_llm_suggestion(draft_id: int) -> dict:
    """人工采纳大模型预审建议（混合阶段）。

    该动作记为「大模型修改 + 人工采纳」，不计入人工修改率——
    修改内容由模型产出，人工只是确认，否则指标无法收敛到 5% 以下。
    """
    with get_db() as conn:
        draft = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
        if not draft:
            raise ValueError("草稿不存在")
        platform = row_to_dict(
            conn.execute("SELECT * FROM platforms WHERE id=?", (draft["platform_id"],)).fetchone()
        )
    meta = draft.get("meta") or {}
    sug = meta.get("llm_review") or {}
    revised = sug.get("revised")
    if not revised:
        return {"applied": False, "message": "没有可采纳的大模型修改建议"}

    before = _snapshot(draft)
    adjusted = apply_rules(
        revised["title"], revised["body_md"], revised.get("summary", ""),
        revised.get("tags") or [], platform.get("rules") or {},
    )
    diff = compute_diff(before["body_md"], revised["body_md"])
    with get_db() as conn:
        conn.execute(
            """INSERT INTO review_records (draft_id,reviewer_type,decision,before_data,after_data,diff,
               changed_chars,total_chars,edit_ratio,score,notes,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (draft_id, "llm", "edit",
             json.dumps(before, ensure_ascii=False), json.dumps(revised, ensure_ascii=False),
             json.dumps(diff["ops"], ensure_ascii=False),
             diff["changed_chars"], diff["total_chars"], diff["edit_ratio"],
             sug.get("score"), "人工采纳大模型预审建议", now()),
        )
        conn.execute(
            """UPDATE drafts SET title=?,summary=?,tags=?,body_md=?,body_html=?,status='approved',
               approved_at=?,updated_at=? WHERE id=?""",
            (adjusted["title"], adjusted["summary"], json.dumps(adjusted["tags"], ensure_ascii=False),
             revised["body_md"], adjusted["body_html"], now(), now(), draft_id),
        )
        meta["adopted_suggestion"] = now()
        conn.execute("UPDATE drafts SET meta=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), draft_id))
    return {"applied": True, "edit_ratio": diff["edit_ratio"], "status": "approved"}


def list_reviews(draft_id: int) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM review_records WHERE draft_id=? ORDER BY id DESC", (draft_id,)
        ).fetchall()
    return [row_to_dict(r) for r in rows]


# ------------------------------------------------------------------ 自动审核队列
#
# 阶段二/三下，草稿生成后无需人工点击即进入大模型审核：
#   阶段二 → 模型预审后置为 pending_human，等人确认（人工仍是发布闸门）；
#   阶段三 → 模型通过即 approved，若开启「自动发布总开关」则直接进入发布队列。
# 队列为单线程串行处理，避免并发调用大模型触发限流，也保证审核顺序可追溯。

import queue as _queue

_queue_in: "_queue.Queue[int]" = _queue.Queue()
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None


def _auto_worker() -> None:
    while True:
        draft_id = _queue_in.get()
        try:
            _process_auto(draft_id)
        except Exception as e:  # 单篇失败不影响后续
            _restore_status(draft_id, str(e))
        finally:
            _queue_in.task_done()


def _restore_status(draft_id: int, err: str) -> None:
    """审核异常时回退状态并记录原因，避免草稿卡在「审核中」。"""
    with get_db() as conn:
        row = conn.execute("SELECT status, meta FROM drafts WHERE id=?", (draft_id,)).fetchone()
        if not row:
            return
        meta = row_to_dict(row).get("meta") or {}
        meta["auto_review_error"] = (err or "")[:300]
        status = row["status"]
        if status == "reviewing":
            status = "pending_review"
        conn.execute(
            "UPDATE drafts SET status=?, meta=?, updated_at=? WHERE id=?",
            (status, json.dumps(meta, ensure_ascii=False), now(), draft_id),
        )


def _process_auto(draft_id: int) -> None:
    s = read_settings()
    stage = s.get("review_stage", "human")
    if stage == "human":
        _restore_status(draft_id, "当前为人工审核阶段，跳过自动审核")
        return
    if not llm.is_configured():
        _restore_status(draft_id, "未配置大模型，无法自动审核")
        return
    with get_db() as conn:
        row = conn.execute("SELECT status FROM drafts WHERE id=?", (draft_id,)).fetchone()
        if not row or row["status"] not in ("pending_review", "pending_human"):
            return
        conn.execute("UPDATE drafts SET status='reviewing', updated_at=? WHERE id=?", (now(), draft_id))
    try:
        llm_review(draft_id, auto_publish=True)
    except Exception:
        raise


def start_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker and _worker.is_alive():
            return
        _worker = threading.Thread(target=_auto_worker, daemon=True, name="llm-review-queue")
        _worker.start()


def enqueue_auto_review(draft_ids: list[int], force: bool = False) -> dict:
    """把草稿送入大模型审核队列。人工审核阶段直接忽略。"""
    stage = read_settings().get("review_stage", "human")
    if stage == "human" and not force:
        return {"queued": 0, "stage": stage, "reason": "当前为人工审核阶段"}
    start_worker()
    queued = 0
    for did in draft_ids:
        with get_db() as conn:
            row = conn.execute("SELECT status, meta FROM drafts WHERE id=?", (int(did),)).fetchone()
            if not row or row["status"] not in ("pending_review", "pending_human"):
                continue
            meta = row_to_dict(row).get("meta") or {}
            meta["auto_review_queued"] = now()
            conn.execute(
                "UPDATE drafts SET meta=?, updated_at=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False), now(), int(did)),
            )
        _queue_in.put(int(did))
        queued += 1
    return {"queued": queued, "stage": stage}


def recover_stale() -> dict:
    """启动时把「审核中」退回待审，并清掉投递标记，交由 resume_pending 重新排队。"""
    with get_db() as conn:
        rows = conn.execute("SELECT id, meta FROM drafts WHERE status='reviewing'").fetchall()
        for r in rows:
            meta = row_to_dict(r).get("meta") or {}
            meta.pop("auto_review_queued", None)
            conn.execute(
                "UPDATE drafts SET status='pending_review', meta=?, updated_at=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False), now(), int(r["id"])),
            )
    return {"requeued": len(rows)}


def resume_pending() -> dict:
    """启动时补投：把尚未投递过的待审草稿重新排队（进程重启后不丢稿）。"""
    stage = read_settings().get("review_stage", "human")
    if stage == "human":
        return {"queued": 0, "stage": stage}
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, meta FROM drafts WHERE status IN ('pending_review','pending_human')"
        ).fetchall()
    ids = []
    for r in rows:
        meta = row_to_dict(r).get("meta") or {}
        if not meta.get("auto_review_queued"):
            ids.append(int(r["id"]))
    if not ids:
        return {"queued": 0, "stage": stage}
    return enqueue_auto_review(ids)
