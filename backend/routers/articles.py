"""素材与草稿生成 API。"""
from __future__ import annotations

import json

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel

from ..db import get_db, row_to_dict
from ..services import draft_service, llm, review_service

router = APIRouter(prefix="/api", tags=["articles"])


class Target(BaseModel):
    platform_id: int
    account_id: int | None = None


class ArticleIn(BaseModel):
    title: str = ""
    raw_text: str = ""
    images: list[dict] = []
    targets: list[Target] = []
    use_llm: bool = True


@router.post("/upload")
async def upload(files: list[UploadFile] = File(...)):
    saved = []
    for f in files:
        content = await f.read()
        try:
            saved.append(draft_service.save_image(f.filename or "image", content))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    return {"items": saved}


@router.post("/articles")
def create_article(payload: ArticleIn):
    if not payload.raw_text.strip():
        raise HTTPException(400, "请输入文章内容")
    if not payload.targets:
        raise HTTPException(400, "请至少选择一个目标平台")
    article_id = draft_service.create_article(payload.title, payload.raw_text, payload.images)
    drafts = draft_service.generate_drafts(
        article_id,
        [t.model_dump() for t in payload.targets],
        use_llm=payload.use_llm,
    )
    # 阶段二/三：草稿生成后自动进入大模型审核队列（人工阶段不会触发）
    auto = review_service.enqueue_auto_review([d["id"] for d in drafts])
    return {
        "article_id": article_id,
        "drafts": drafts,
        "llm_enabled": llm.is_configured(),
        "auto_review": auto,
    }


@router.get("/articles/{article_id}")
def get_article(article_id: int):
    with get_db() as conn:
        art = row_to_dict(conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone())
        if not art:
            raise HTTPException(404, "素材不存在")
        drafts = conn.execute(
            """SELECT d.id,d.title,d.status,d.platform_id,p.name AS platform_name,p.color
               FROM drafts d JOIN platforms p ON p.id=d.platform_id WHERE d.article_id=?
               ORDER BY p.sort""", (article_id,)
        ).fetchall()
    art["drafts"] = [dict(d) for d in drafts]
    return art
