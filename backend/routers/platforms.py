"""平台管理 API：内置平台 + 用户自定义平台（步骤 DSL 与格式规则）。"""
from __future__ import annotations

import json
import re
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..db import get_db, now, row_to_dict

router = APIRouter(prefix="/api/platforms", tags=["platforms"])

DEFAULT_RULES = {
    "title_min": 5, "title_max": 40, "summary_max": 100, "body_max_chars": 30000,
    "max_images": 20, "min_images": 0, "tags_min": 0, "tags_max": 3,
    "strip_external_links": True, "allow_html": True, "heading_map": {"h1": "h2"},
    "style_hint": "", "notes": [],
}


class PlatformIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    key: str | None = None
    category: str = "图文"
    icon: str = ""
    color: str = "#4f6ef7"
    login_url: str = ""
    editor_url: str = ""
    steps: list[dict] = []
    rules: dict = {}
    notes: str = ""
    enabled: bool = True


@router.get("")
def list_platforms(with_accounts: bool = True):
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM platforms ORDER BY sort, id").fetchall()
        items = [row_to_dict(r) for r in rows]
        if with_accounts:
            accs = conn.execute("SELECT id, platform_id, name, status FROM accounts").fetchall()
            by_plat: dict[int, list] = {}
            for a in accs:
                by_plat.setdefault(a["platform_id"], []).append(dict(a))
            for it in items:
                it["accounts"] = by_plat.get(it["id"], [])
    return {"items": items}


@router.get("/{platform_id}")
def get_platform(platform_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM platforms WHERE id=?", (platform_id,)).fetchone()
    if not row:
        raise HTTPException(404, "平台不存在")
    return row_to_dict(row)


def _slug(name: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
    return base or f"custom_{uuid.uuid4().hex[:6]}"


@router.post("")
def create_platform(payload: PlatformIn):
    key = (payload.key or _slug(payload.name)).strip()
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM platforms WHERE key=?", (key,)).fetchone():
            key = f"{key}_{uuid.uuid4().hex[:4]}"
        rules = dict(DEFAULT_RULES)
        rules.update(payload.rules or {})
        ts = now()
        cur = conn.execute(
            """INSERT INTO platforms (key,name,category,icon,color,login_url,editor_url,steps,rules,
               builtin,enabled,sort,notes,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,0,?,?,?,?,?)""",
            (key, payload.name, payload.category, payload.icon or payload.name[:1], payload.color,
             payload.login_url, payload.editor_url,
             json.dumps(payload.steps, ensure_ascii=False), json.dumps(rules, ensure_ascii=False),
             1 if payload.enabled else 0, 900, payload.notes, ts, ts),
        )
        pid = int(cur.lastrowid)
        return row_to_dict(conn.execute("SELECT * FROM platforms WHERE id=?", (pid,)).fetchone())


@router.put("/{platform_id}")
def update_platform(platform_id: int, payload: dict):
    allowed = {"name", "category", "icon", "color", "login_url", "editor_url",
               "steps", "rules", "notes", "enabled", "sort"}
    fields, values = [], []
    for k, v in payload.items():
        if k not in allowed:
            continue
        if k in ("steps", "rules"):
            v = json.dumps(v, ensure_ascii=False)
        if k == "enabled":
            v = 1 if v else 0
        fields.append(f"{k}=?")
        values.append(v)
    if not fields:
        raise HTTPException(400, "没有可更新的字段")
    values.append(now())
    with get_db() as conn:
        conn.execute(f"UPDATE platforms SET {', '.join(fields)}, updated_at=? WHERE id=?",
                     (*values, platform_id))
        row = conn.execute("SELECT * FROM platforms WHERE id=?", (platform_id,)).fetchone()
    if not row:
        raise HTTPException(404, "平台不存在")
    return row_to_dict(row)


@router.delete("/{platform_id}")
def delete_platform(platform_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM platforms WHERE id=?", (platform_id,)).fetchone()
        if not row:
            raise HTTPException(404, "平台不存在")
        if row["builtin"]:
            raise HTTPException(400, "内置平台不可删除，可将其停用")
        conn.execute("DELETE FROM platforms WHERE id=?", (platform_id,))
    return {"ok": True}


@router.post("/{platform_id}/duplicate")
def duplicate_platform(platform_id: int):
    """复制内置平台作为自定义平台模板，便于快速适配新站点。"""
    with get_db() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM platforms WHERE id=?", (platform_id,)).fetchone())
        if not row:
            raise HTTPException(404, "平台不存在")
        key = f"{row['key']}_copy_{uuid.uuid4().hex[:4]}"
        ts = now()
        cur = conn.execute(
            """INSERT INTO platforms (key,name,category,icon,color,login_url,editor_url,steps,rules,
               builtin,enabled,sort,notes,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,0,1,?,?,?,?)""",
            (key, row["name"] + "（副本）", row["category"], row["icon"], row["color"],
             row["login_url"], row["editor_url"], json.dumps(row["steps"], ensure_ascii=False),
             json.dumps(row["rules"], ensure_ascii=False), 901, row["notes"], ts, ts),
        )
        return row_to_dict(conn.execute("SELECT * FROM platforms WHERE id=?", (cur.lastrowid,)).fetchone())
