"""统计与看板 API。"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter

from ..db import get_db, row_to_dict
from ..services import review_service

router = APIRouter(prefix="/api", tags=["stats"])

STATUS_LABEL = {
    "pending_review": "待审核", "pending_human": "待人工确认", "approved": "已通过",
    "rejected": "已驳回", "publishing": "发布中", "published": "已发布", "failed": "发布失败",
}


@router.get("/dashboard")
def dashboard():
    today = datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        by_status = {r["status"]: r["c"] for r in conn.execute(
            "SELECT status, COUNT(*) c FROM drafts GROUP BY status").fetchall()}
        today_created = conn.execute(
            "SELECT COUNT(*) c FROM drafts WHERE created_at LIKE ?", (f"{today}%",)
        ).fetchone()["c"]
        today_published = conn.execute(
            "SELECT COUNT(*) c FROM drafts WHERE status='published' AND published_at LIKE ?",
            (f"{today}%",)
        ).fetchone()["c"]
        total_published = conn.execute(
            "SELECT COUNT(*) c FROM drafts WHERE status='published'").fetchone()["c"]
        by_platform = [dict(r) for r in conn.execute(
            """SELECT p.name, p.color, COUNT(d.id) total,
                      SUM(CASE WHEN d.status='published' THEN 1 ELSE 0 END) published,
                      SUM(CASE WHEN d.status IN ('pending_review','pending_human') THEN 1 ELSE 0 END) pending
               FROM platforms p LEFT JOIN drafts d ON d.platform_id=p.id
               GROUP BY p.id ORDER BY p.sort""").fetchall()]
        recent = [dict(r) for r in conn.execute(
            """SELECT d.id,d.title,d.status,d.score,d.created_at,p.name AS platform_name,p.color
               FROM drafts d JOIN platforms p ON p.id=d.platform_id
               ORDER BY d.id DESC LIMIT 8""").fetchall()]
        recent_reviews = [dict(r) for r in conn.execute(
            """SELECT r.id,r.reviewer_type,r.decision,r.edit_ratio,r.score,r.created_at,
                      d.title AS draft_title,p.name AS platform_name
               FROM review_records r JOIN drafts d ON d.id=r.draft_id
               JOIN platforms p ON p.id=d.platform_id ORDER BY r.id DESC LIMIT 8""").fetchall()]
        events = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM stage_events ORDER BY id DESC LIMIT 5").fetchall()]
        accounts_total = conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"]
        accounts_online = conn.execute(
            "SELECT COUNT(*) c FROM accounts WHERE status='online'").fetchone()["c"]

    for it in recent:
        it["status_label"] = STATUS_LABEL.get(it["status"], it["status"])

    return {
        "counts": {
            "pending": by_status.get("pending_review", 0) + by_status.get("pending_human", 0),
            "approved": by_status.get("approved", 0),
            "published": total_published,
            "failed": by_status.get("failed", 0),
            "rejected": by_status.get("rejected", 0),
            "today_created": today_created,
            "today_published": today_published,
            "accounts_total": accounts_total,
            "accounts_online": accounts_online,
        },
        "by_status": by_status,
        "by_platform": by_platform,
        "recent_drafts": recent,
        "recent_reviews": recent_reviews,
        "stage_events": events,
        "metrics": review_service.get_metrics(),
    }


@router.get("/stats/trend")
def trend(days: int = 14):
    days = max(3, min(days, 60))
    start = datetime.now() - timedelta(days=days - 1)
    labels = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]
    created = {k: 0 for k in labels}
    published = {k: 0 for k in labels}
    with get_db() as conn:
        for r in conn.execute(
            "SELECT substr(created_at,1,10) d, COUNT(*) c FROM drafts WHERE created_at>=? GROUP BY d",
            (start.strftime("%Y-%m-%d"),)
        ).fetchall():
            if r["d"] in created:
                created[r["d"]] = r["c"]
        for r in conn.execute(
            """SELECT substr(published_at,1,10) d, COUNT(*) c FROM drafts
               WHERE status='published' AND published_at>=? GROUP BY d""",
            (start.strftime("%Y-%m-%d"),)
        ).fetchall():
            if r["d"] in published:
                published[r["d"]] = r["c"]
    return {
        "labels": labels,
        "created": [created[k] for k in labels],
        "published": [published[k] for k in labels],
    }


@router.get("/stats/review-quality")
def review_quality(limit: int = 20):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT r.id,r.reviewer_type,r.decision,r.edit_ratio,r.score,r.created_at,
                      d.title AS draft_title,p.name AS platform_name
               FROM review_records r JOIN drafts d ON d.id=r.draft_id
               JOIN platforms p ON p.id=d.platform_id ORDER BY r.id DESC LIMIT ?""", (limit,)
        ).fetchall()
        agg = conn.execute(
            """SELECT reviewer_type, COUNT(*) total,
                      SUM(CASE WHEN decision='edit' THEN 1 ELSE 0 END) edited,
                      AVG(edit_ratio) avg_ratio
               FROM review_records GROUP BY reviewer_type"""
        ).fetchall()
    return {
        "items": [dict(r) for r in rows],
        "aggregate": [dict(r) for r in agg],
    }
