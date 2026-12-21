"""草稿生成：素材 → 语义整合 → 平台格式适配 → 草稿入库。"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from ..config import IMAGES_DIR
from ..db import get_db, now, row_to_dict
from . import llm
from .textfmt import apply_rules, compliance_scan, md_to_html

MAX_IMAGES = 20
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def save_image(filename: str, content: bytes) -> dict:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise ValueError("仅支持 jpg / png / gif / webp / bmp 格式的图片")
    if len(content) > 15 * 1024 * 1024:
        raise ValueError("单张图片不得超过 15MB")
    name = f"{uuid.uuid4().hex}{ext}"
    (IMAGES_DIR / name).write_bytes(content)
    return {
        "name": Path(filename).stem,
        "file": name,
        "url": f"/media/{name}",
        "path": str(IMAGES_DIR / name),
        "size": len(content),
    }


def create_article(title: str, raw_text: str, images: list[dict]) -> int:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO articles (title, raw_text, images, source, created_at) VALUES (?,?,?,?,?)",
            (title or "", raw_text or "", json.dumps(images, ensure_ascii=False), "manual", now()),
        )
        return int(cur.lastrowid)


def _build_prompt(title: str, raw_text: str, platform: dict, image_count: int) -> list[dict]:
    rules = platform.get("rules") or {}
    style = rules.get("style_hint") or "语言自然、结构清晰。"
    t_max = rules.get("title_max") or 30
    t_min = rules.get("title_min") or 5
    summary_max = rules.get("summary_max") or 0
    tags_max = rules.get("tags_max") or 0

    sys = (
        "你是资深中文内容编辑，负责把作者提供的原始素材整理成可直接发布的成稿。"
        "必须忠实于素材事实，禁止编造数据、人物、引语或事件；不得添加素材中不存在的结论。"
        "只输出合法 JSON，不要输出任何解释性文字。"
    )
    user = f"""【目标平台】{platform['name']}
【平台写作要求】{style}
【标题长度】{t_min}-{t_max} 个字符（中文按字计）
【摘要要求】{"必须输出，不超过 %d 字" % summary_max if summary_max else "可留空字符串"}
【标签要求】{"输出 %s 个" % (("1-%d" % tags_max) if tags_max else "若干") if tags_max else "可留空数组"}
【配图数量】{image_count} 张（图片由系统在发布时插入，正文中不要写图片占位符）
【作者拟用标题】{title or "（未提供，请自拟）"}

【原始素材】
{raw_text}

请完成以下工作：
1. 语义整合：合并重复表述、补齐逻辑衔接、纠正明显错别字，使全文成为一篇连贯文章；
2. 平台适配：按目标平台的阅读习惯与结构偏好重组段落、设置小标题；
3. 合规自查：不使用绝对化用语、医疗功效断言、收益承诺与站外引流话术；
4. 输出 JSON：{{"title": "标题", "summary": "摘要", "tags": ["标签"], "body_markdown": "正文，使用 Markdown，二级标题用 ##"}}
正文长度控制在 600-2000 字之间，段落短小，避免大段密集文字。"""
    return [{"role": "system", "content": sys}, {"role": "user", "content": user}]


def _fallback_body(raw_text: str) -> str:
    """无大模型时：按空行切段，首行作标题。"""
    text = (raw_text or "").strip()
    if not text:
        return ""
    lines = [ln.strip() for ln in text.split("\n")]
    blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
    return "\n\n".join(blocks) if blocks else "\n".join(lines)


def _split_title_from_body(body_md: str) -> tuple[str, str]:
    """从无标题的素材中拆出标题与正文。

    单行素材（用户只贴了一句话）不能整行当标题后从正文切掉，
    否则会生成正文为空的草稿；此时标题取截断值，正文保留全文。
    """
    lines = body_md.split("\n")
    first = lines[0][:40]
    rest = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""
    if rest:
        return first, rest
    return first[:30], body_md


def generate_drafts(article_id: int, targets: list[dict], use_llm: bool = True) -> list[dict]:
    """targets: [{platform_id, account_id}]，逐平台生成草稿。"""
    with get_db() as conn:
        art = row_to_dict(conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone())
    if not art:
        raise ValueError("素材不存在")

    images = art.get("images") or []
    results: list[dict] = []
    llm_error: str | None = None

    for target in targets:
        pid = int(target["platform_id"])
        with get_db() as conn:
            plat = row_to_dict(conn.execute("SELECT * FROM platforms WHERE id=?", (pid,)).fetchone())
        if not plat:
            continue
        rules = plat.get("rules") or {}

        base_title = art.get("title") or ""
        body_md = ""
        summary = ""
        tags: list[str] = []
        extra_warn: list[dict] = []
        used_llm = False

        if use_llm and llm.is_configured():
            try:
                data = llm.chat_json(_build_prompt(base_title, art.get("raw_text", ""), plat, len(images)))
                base_title = (data.get("title") or base_title).strip()
                body_md = (data.get("body_markdown") or "").strip()
                summary = (data.get("summary") or "").strip()
                tags = [str(t) for t in (data.get("tags") or [])]
                used_llm = True
            except llm.LLMError as e:
                llm_error = str(e)
            except Exception as e:  # pragma: no cover
                llm_error = f"大模型调用异常：{e}"

        if not body_md:
            body_md = _fallback_body(art.get("raw_text", ""))
            if not base_title:
                base_title, body_md = _split_title_from_body(body_md)
            extra_warn.append({
                "level": "info",
                "field": "meta",
                "message": "未启用大模型或调用失败，本稿按原文结构与平台规则生成"
                           + (f"（{llm_error}）" if llm_error else ""),
            })

        if not (body_md or "").strip():
            extra_warn.append({
                "level": "error",
                "field": "body",
                "message": "正文为空，无法发布。请补充素材或手动填写正文后重新生成。",
            })

        adjusted = apply_rules(base_title, body_md, summary, tags, rules)

        # 本地合规扫描（基于正文纯文本）
        scan_text = adjusted["title"] + "\n" + adjusted["body_html"]
        from .textfmt import html_to_text
        issues = compliance_scan(html_to_text(scan_text))
        for it in issues:
            extra_warn.append({
                "level": "warn",
                "field": "compliance",
                "message": f"合规提示：出现「{it['word']}」，{it['reason']}",
            })

        warnings = adjusted["warnings"] + extra_warn
        meta = {
            "used_llm": used_llm,
            "platform_key": plat["key"],
            "platform_name": plat["name"],
            "image_count": len(images),
            "body_chars": adjusted["body_chars"],
        }
        ts = now()
        with get_db() as conn:
            cur = conn.execute(
                """INSERT INTO drafts (article_id, platform_id, account_id, title, summary, tags,
                   body_md, body_html, warnings, status, review_stage, meta, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    article_id, pid, target.get("account_id"),
                    adjusted["title"], adjusted["summary"],
                    json.dumps(adjusted["tags"], ensure_ascii=False),
                    body_md, adjusted["body_html"],
                    json.dumps(warnings, ensure_ascii=False),
                    "pending_review", "human",
                    json.dumps(meta, ensure_ascii=False), ts, ts,
                ),
            )
            did = int(cur.lastrowid)
            row = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (did,)).fetchone())
        row["platform_name"] = plat["name"]
        row["platform_color"] = plat.get("color")
        results.append(row)

    return results


def regenerate_draft(draft_id: int) -> dict:
    """按当前素材与平台规则重新生成单个草稿（保留人工编辑前的版本到 meta）。"""
    with get_db() as conn:
        draft = row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
    if not draft:
        raise ValueError("草稿不存在")
    with get_db() as conn:
        art = row_to_dict(conn.execute("SELECT * FROM articles WHERE id=?", (draft["article_id"],)).fetchone())
        plat = row_to_dict(conn.execute("SELECT * FROM platforms WHERE id=?", (draft["platform_id"],)).fetchone())
    if not art or not plat:
        raise ValueError("素材或平台已删除")

    images = art.get("images") or []
    body_md, title, summary, tags = "", art.get("title") or "", "", []
    if llm.is_configured():
        data = llm.chat_json(_build_prompt(title, art.get("raw_text", ""), plat, len(images)))
        title = (data.get("title") or title).strip()
        body_md = (data.get("body_markdown") or "").strip()
        summary = (data.get("summary") or "").strip()
        tags = [str(t) for t in (data.get("tags") or [])]
    if not body_md:
        body_md = _fallback_body(art.get("raw_text", ""))
        if not title:
            title, body_md = _split_title_from_body(body_md)

    adjusted = apply_rules(title, body_md, summary, tags, plat.get("rules") or {})
    with get_db() as conn:
        conn.execute(
            """UPDATE drafts SET title=?, summary=?, tags=?, body_md=?, body_html=?, warnings=?,
               status='pending_review', updated_at=? WHERE id=?""",
            (adjusted["title"], adjusted["summary"], json.dumps(adjusted["tags"], ensure_ascii=False),
             body_md, adjusted["body_html"], json.dumps(adjusted["warnings"], ensure_ascii=False),
             now(), draft_id),
        )
        return row_to_dict(conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
