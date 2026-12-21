"""草稿、审核与发布 API。"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import read_settings
from ..db import get_db, now, row_to_dict
from ..services import draft_service, llm, publisher, review_service
from ..services.diffutil import short_summary
from ..services.textfmt import apply_rules

router = APIRouter(prefix="/api", tags=["drafts"])

STATUS_LABEL = {
    "pending_review": "待审核",
    "reviewing": "大模型审核中",
    "pending_human": "待人工确认",
    "approved": "已通过",
    "rejected": "已驳回",
    "publishing": "发布中",
    "published": "已发布",
    "unverified": "待确认发布结果",
    "failed": "发布失败",
}


def _draft_detail(draft_id: int) -> dict:
    with get_db() as conn:
        draft = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
        if not draft:
            raise HTTPException(404, "草稿不存在")
        platform = row_to_dict(
            conn.execute("SELECT * FROM platforms WHERE id=?", (draft["platform_id"],)).fetchone()
        )
        account = row_to_dict(
            conn.execute("SELECT * FROM accounts WHERE id=?", (draft.get("account_id"),)).fetchone()
        ) if draft.get("account_id") else {}
        article = row_to_dict(
            conn.execute("SELECT * FROM articles WHERE id=?", (draft.get("article_id"),)).fetchone()
        ) if draft.get("article_id") else {}
        reviews = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM review_records WHERE draft_id=? ORDER BY id DESC", (draft_id,)
        ).fetchall()]
        pubs = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM publish_records WHERE draft_id=? ORDER BY id DESC", (draft_id,)
        ).fetchall()]
    draft["platform"] = platform
    # 未绑定账号必须返回 None：空对象 {} 在 JS 中是真值，会让前端误判「已绑定」
    draft["account"] = account or None
    draft["account_bound"] = bool(account)
    draft["images"] = article.get("images") or []
    draft["reviews"] = reviews
    draft["publishes"] = pubs
    draft["status_label"] = STATUS_LABEL.get(draft["status"], draft["status"])
    draft["settings"] = {
        "stage": read_settings().get("review_stage"),
        "auto_publish_enabled": read_settings().get("auto_publish_enabled"),
        "publish_mode": read_settings().get("publish_mode"),
        "score_threshold": read_settings().get("auto_llm_score_threshold"),
    }
    return draft


@router.get("/drafts")
def list_drafts(status: str = "", platform_id: int | None = None, q: str = "",
                limit: int = 50, offset: int = 0):
    where, args = [], []
    if status:
        statuses = [s for s in status.split(",") if s]
        where.append(f"d.status IN ({','.join('?' * len(statuses))})")
        args.extend(statuses)
    if platform_id:
        where.append("d.platform_id=?")
        args.append(platform_id)
    if q:
        where.append("(d.title LIKE ? OR d.body_md LIKE ?)")
        args.extend([f"%{q}%", f"%{q}%"])
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) c FROM drafts d {clause}", args).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT d.id,d.title,d.status,d.review_stage,d.score,d.created_at,d.updated_at,
                       d.platform_id,d.account_id,p.name AS platform_name,p.color AS platform_color,
                       a.name AS account_name,
                       json_array_length(d.warnings) AS warning_count
                FROM drafts d JOIN platforms p ON p.id=d.platform_id
                LEFT JOIN accounts a ON a.id=d.account_id
                {clause} ORDER BY d.id DESC LIMIT ? OFFSET ?""",
            (*args, limit, offset),
        ).fetchall()
    items = [dict(r) for r in rows]
    for it in items:
        it["status_label"] = STATUS_LABEL.get(it["status"], it["status"])
    return {"items": items, "total": total}


@router.get("/drafts/{draft_id}")
def get_draft(draft_id: int):
    return _draft_detail(draft_id)


class DraftSave(BaseModel):
    title: str | None = None
    summary: str | None = None
    tags: list[str] | None = None
    body_md: str | None = None


@router.put("/drafts/{draft_id}")
def save_draft(draft_id: int, payload: DraftSave):
    with get_db() as conn:
        draft = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
        if not draft:
            raise HTTPException(404, "草稿不存在")
        plat = row_to_dict(
            conn.execute("SELECT * FROM platforms WHERE id=?", (draft["platform_id"],)).fetchone()
        )
    title = payload.title if payload.title is not None else draft["title"]
    summary = payload.summary if payload.summary is not None else draft["summary"]
    tags = payload.tags if payload.tags is not None else draft["tags"]
    body_md = payload.body_md if payload.body_md is not None else draft["body_md"]
    adjusted = apply_rules(title, body_md, summary, tags, plat.get("rules") or {})
    with get_db() as conn:
        conn.execute(
            """UPDATE drafts SET title=?,summary=?,tags=?,body_md=?,body_html=?,warnings=?,updated_at=?
               WHERE id=?""",
            (adjusted["title"], adjusted["summary"], json.dumps(adjusted["tags"], ensure_ascii=False),
             body_md, adjusted["body_html"], json.dumps(adjusted["warnings"], ensure_ascii=False),
             now(), draft_id),
        )
    return _draft_detail(draft_id)


@router.delete("/drafts/{draft_id}")
def delete_draft(draft_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM drafts WHERE id=?", (draft_id,))
    return {"ok": True}


class BindIn(BaseModel):
    account_id: int | None = None       # 传 null 表示解绑


@router.post("/drafts/{draft_id}/bind")
def bind_account(draft_id: int, payload: BindIn):
    """绑定 / 更换 / 解绑发布账号。

    更换与解绑是常见操作：账号失效、换号重发、误绑都需要改，
    因此不再限定「仅未绑定时可绑」。
    """
    with get_db() as conn:
        draft = conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
        if not draft:
            raise HTTPException(404, "草稿不存在")
        if draft["status"] == "publishing":
            raise HTTPException(409, "该草稿正在发布中，请等待发布结束再调整账号")
        if payload.account_id is None:
            conn.execute("UPDATE drafts SET account_id=NULL, updated_at=? WHERE id=?", (now(), draft_id))
            return _draft_detail(draft_id)
        acc = conn.execute("SELECT * FROM accounts WHERE id=?", (payload.account_id,)).fetchone()
        if not acc:
            raise HTTPException(404, "账号不存在")
        if acc["platform_id"] != draft["platform_id"]:
            raise HTTPException(400, "账号与草稿平台不匹配，请选择同一平台下的账号")
        conn.execute("UPDATE drafts SET account_id=?, updated_at=? WHERE id=?",
                     (payload.account_id, now(), draft_id))
    return _draft_detail(draft_id)


@router.post("/drafts/{draft_id}/regenerate")
def regenerate(draft_id: int):
    try:
        draft_service.regenerate_draft(draft_id)
    except llm.LLMError as e:
        raise HTTPException(400, str(e)) from e
    review_service.enqueue_auto_review([draft_id])
    return _draft_detail(draft_id)


@router.post("/drafts/{draft_id}/llm-review")
def llm_review(draft_id: int, auto_publish: bool = True):
    try:
        result = review_service.llm_review(draft_id, auto_publish=auto_publish)
    except llm.LLMError as e:
        raise HTTPException(400, str(e)) from e
    return {"result": result, "draft": _draft_detail(draft_id)}


class ReviewIn(BaseModel):
    decision: str = "approve"          # approve | edit | reject
    title: str | None = None
    summary: str | None = None
    tags: list[str] | None = None
    body_md: str | None = None
    notes: str = ""
    duration_ms: int = 0


@router.post("/drafts/{draft_id}/review")
def human_review(draft_id: int, payload: ReviewIn):
    if payload.decision not in ("approve", "edit", "reject"):
        raise HTTPException(400, "审核动作不合法")
    result = review_service.human_review(draft_id, payload.model_dump())
    return {"result": result, "draft": _draft_detail(draft_id)}


@router.post("/drafts/{draft_id}/accept-suggestion")
def accept_suggestion(draft_id: int):
    result = review_service.accept_llm_suggestion(draft_id)
    return {"result": result, "draft": _draft_detail(draft_id)}


@router.post("/review/queue-pending")
def queue_pending():
    """把当前全部待审草稿送入大模型审核队列（阶段二/三可用）。"""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id FROM drafts WHERE status IN ('pending_review','pending_human') ORDER BY id"
        ).fetchall()
    return review_service.enqueue_auto_review([int(r["id"]) for r in rows])


class PublishIn(BaseModel):
    mode: str | None = None
    headless: bool | None = None
    force: bool = False


@router.post("/drafts/{draft_id}/publish")
def publish(draft_id: int, payload: PublishIn | None = None):
    payload = payload or PublishIn()
    with get_db() as conn:
        draft = conn.execute(
            "SELECT id,status,account_id,platform_id FROM drafts WHERE id=?", (draft_id,)
        ).fetchone()
    if not draft:
        raise HTTPException(404, "草稿不存在")
    if draft["status"] == "publishing":
        raise HTTPException(409, "该草稿正在发布中，请稍候")
    if draft["status"] == "published" and not payload.force:
        raise HTTPException(400, "该草稿已发布。如需再次发布，请确认后重试")
    if draft["status"] not in ("approved", "failed", "unverified", "published"):
        raise HTTPException(400, "该草稿尚未通过审核，不能发布")
    if not draft["account_id"]:
        # 未绑定账号：平台只有一个账号时自动补绑，多账号必须人工指定
        acc_id, note = review_service.resolve_publish_account(dict(draft))
        if not acc_id:
            raise HTTPException(400, f"{note}。请在草稿详情「发布账号」中选择账号后重试")
        with get_db() as conn:
            conn.execute("UPDATE drafts SET account_id=?, updated_at=? WHERE id=?",
                         (acc_id, now(), draft_id))
    try:
        return publisher.start_publish_async([draft_id], headless=payload.headless, mode=payload.mode,
                                        force=payload.force)
    except publisher.PublishPreflightError as e:
        raise HTTPException(400, str(e)) from e
    except publisher.PublishBusy as e:
        raise HTTPException(409, str(e)) from e


class BatchPublishIn(BaseModel):
    ids: list[int]
    mode: str | None = None
    headless: bool | None = None
    force: bool = False


@router.post("/drafts/batch-publish")
def batch_publish(payload: BatchPublishIn):
    if not payload.ids:
        raise HTTPException(400, "请选择要发布的草稿")
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT id,status,account_id,platform_id FROM drafts
                WHERE id IN ({','.join('?' * len(payload.ids))})""",
            payload.ids,
        ).fetchall()
    bad = [r["id"] for r in rows if r["status"] not in ("approved", "failed", "unverified", "published")]
    busy = [r["id"] for r in rows if r["status"] == "publishing"]
    published = [r["id"] for r in rows if r["status"] == "published"]
    if bad:
        raise HTTPException(400, f"草稿 {bad} 未通过审核，无法发布")
    if busy:
        raise HTTPException(409, f"草稿 {busy} 正在发布中，请稍候")
    if published and not payload.force:
        raise HTTPException(400, f"草稿 {published} 已发布，如需重复发布请先确认")

    # 未绑定账号：平台仅一个账号时自动补绑，多账号逐个报出，避免整批失败无提示
    no_acc: list[str] = []
    for r in rows:
        if r["account_id"]:
            continue
        acc_id, note = review_service.resolve_publish_account(dict(r))
        if acc_id:
            with get_db() as conn:
                conn.execute("UPDATE drafts SET account_id=?, updated_at=? WHERE id=?",
                             (acc_id, now(), r["id"]))
        else:
            no_acc.append(f"#{r['id']}（{note}）")
    if no_acc:
        raise HTTPException(400, "以下草稿无法确定发布账号：" + "；".join(no_acc))

    try:
        return publisher.start_publish_async(payload.ids, headless=payload.headless, mode=payload.mode,
                                        force=payload.force)
    except publisher.PublishPreflightError as e:
        raise HTTPException(400, str(e)) from e
    except publisher.PublishBusy as e:
        raise HTTPException(409, str(e)) from e


@router.post("/drafts/{draft_id}/confirm-published")
def confirm_published(draft_id: int):
    """人工在平台侧确认已发布后，把「待确认」草稿落为已发布。"""
    with get_db() as conn:
        row = conn.execute("SELECT status FROM drafts WHERE id=?", (draft_id,)).fetchone()
        if not row:
            raise HTTPException(404, "草稿不存在")
        if row["status"] != "unverified":
            raise HTTPException(400, "仅「待确认发布结果」的草稿需要人工确认")
        conn.execute("UPDATE drafts SET status='published', published_at=?, updated_at=? WHERE id=?",
                     (now(), now(), draft_id))
        conn.execute(
            """UPDATE publish_records SET status='success', verified=1, error_code='manual_confirmed',
               error='人工确认已发布' WHERE id=(
                 SELECT id FROM publish_records WHERE draft_id=? ORDER BY id DESC LIMIT 1)""",
            (draft_id,),
        )
    return _draft_detail(draft_id)


@router.get("/jobs/{job_id}")
def job(job_id: str):
    return publisher.job_status(job_id)


@router.get("/publish/preflight")
def publish_preflight(ids: str = "", mode: str | None = None):
    """发布前置条件检查：告诉界面「现在能不能自动发布、缺什么」。"""
    draft_ids = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    return publisher.preflight(draft_ids or None, mode)


@router.get("/publish-records")
def publish_records(limit: int = 60):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT pr.*, d.title AS draft_title, d.status AS draft_status,
                      p.name AS platform_name, p.color AS platform_color, a.name AS account_name
               FROM publish_records pr
               JOIN drafts d ON d.id = pr.draft_id
               JOIN platforms p ON p.id = d.platform_id
               LEFT JOIN accounts a ON a.id = pr.account_id
               ORDER BY pr.id DESC LIMIT ?""", (limit,)
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/reviews/recent")
def recent_reviews(limit: int = 30):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT r.*, d.title AS draft_title, p.name AS platform_name
               FROM review_records r JOIN drafts d ON d.id=r.draft_id
               JOIN platforms p ON p.id=d.platform_id
               ORDER BY r.id DESC LIMIT ?""", (limit,)
        ).fetchall()
    items = []
    for r in rows:
        d = row_to_dict(r)
        d["diff_summary"] = short_summary({"ops": d.get("diff") or []})
        items.append(d)
    return {"items": items}


@router.get("/metrics")
def metrics(window_days: int | None = None):
    return review_service.get_metrics(window_days)


class StageIn(BaseModel):
    stage: str
    reason: str = "手动调整"


@router.post("/stage")
def set_stage(payload: StageIn):
    try:
        result = review_service.set_stage(payload.stage, payload.reason)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {**result, "metrics": review_service.get_metrics()}


@router.get("/stage-events")
def stage_events(limit: int = 30):
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM stage_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [row_to_dict(r) for r in rows]}
