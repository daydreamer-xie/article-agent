"""账号管理 API：多平台多账号，每个账号独立浏览器配置目录。"""
from __future__ import annotations

import json
import shutil

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..config import PROFILES_DIR
from ..db import get_db, now, row_to_dict
from ..services import publisher

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


class AccountIn(BaseModel):
    platform_id: int
    name: str = Field(min_length=1, max_length=60)
    remark: str = ""
    extra: dict = {}


@router.get("")
def list_accounts(platform_id: int | None = None):
    sql = """SELECT a.*, p.name AS platform_name, p.color AS platform_color, p.icon AS platform_icon,
                    p.key AS platform_key
             FROM accounts a JOIN platforms p ON p.id = a.platform_id"""
    args: tuple = ()
    if platform_id:
        sql += " WHERE a.platform_id=?"
        args = (platform_id,)
    sql += " ORDER BY p.sort, a.id"
    with get_db() as conn:
        rows = conn.execute(sql, args).fetchall()
    return {"items": [row_to_dict(r) for r in rows]}


@router.post("")
def create_account(payload: AccountIn):
    with get_db() as conn:
        plat = conn.execute("SELECT * FROM platforms WHERE id=?", (payload.platform_id,)).fetchone()
        if not plat:
            raise HTTPException(404, "平台不存在")
        cur = conn.execute(
            "INSERT INTO accounts (platform_id,name,remark,status,extra,created_at) VALUES (?,?,?,?,?,?)",
            (payload.platform_id, payload.name, payload.remark, "offline",
             json.dumps(payload.extra, ensure_ascii=False), now()),
        )
        aid = int(cur.lastrowid)
        profile_dir = PROFILES_DIR / f"account_{aid}"
        profile_dir.mkdir(parents=True, exist_ok=True)
        conn.execute("UPDATE accounts SET profile_dir=? WHERE id=?", (str(profile_dir), aid))
        row = conn.execute(
            """SELECT a.*, p.name AS platform_name, p.color AS platform_color
               FROM accounts a JOIN platforms p ON p.id=a.platform_id WHERE a.id=?""", (aid,)
        ).fetchone()
    return row_to_dict(row)


@router.put("/{account_id}")
def update_account(account_id: int, payload: dict):
    allowed = {"name", "remark", "status", "extra"}
    fields, values = [], []
    for k, v in payload.items():
        if k not in allowed:
            continue
        if k == "extra":
            v = json.dumps(v, ensure_ascii=False)
        fields.append(f"{k}=?")
        values.append(v)
    if not fields:
        raise HTTPException(400, "没有可更新的字段")
    with get_db() as conn:
        conn.execute(f"UPDATE accounts SET {', '.join(fields)} WHERE id=?", (*values, account_id))
        row = conn.execute(
            """SELECT a.*, p.name AS platform_name, p.color AS platform_color
               FROM accounts a JOIN platforms p ON p.id=a.platform_id WHERE a.id=?""", (account_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "账号不存在")
    return row_to_dict(row)


@router.delete("/{account_id}")
def delete_account(account_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            raise HTTPException(404, "账号不存在")
        conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
    profile = PROFILES_DIR / f"account_{account_id}"
    if profile.exists():
        shutil.rmtree(profile, ignore_errors=True)
    return {"ok": True}


@router.post("/{account_id}/login")
def login(account_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    if not row:
        raise HTTPException(404, "账号不存在")
    with get_db() as conn:
        conn.execute("UPDATE accounts SET status='logging_in' WHERE id=?", (account_id,))
    result = publisher.start_login(account_id)
    if not result.get("ok"):
        with get_db() as conn:
            conn.execute("UPDATE accounts SET status='offline' WHERE id=?", (account_id,))
    return result


@router.get("/{account_id}/status")
def status(account_id: int):
    with get_db() as conn:
        row = conn.execute(
            "SELECT id,name,status,last_login_at FROM accounts WHERE id=?", (account_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "账号不存在")
    return dict(row)


@router.post("/{account_id}/mark-online")
def mark_online(account_id: int):
    """手动标记为已登录（用于扫码流程无法自动识别时的兜底）。"""
    with get_db() as conn:
        conn.execute("UPDATE accounts SET status='online', last_login_at=? WHERE id=?",
                     (now(), account_id))
    return {"ok": True}
