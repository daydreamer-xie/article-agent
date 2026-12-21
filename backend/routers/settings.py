"""设置与系统信息 API。"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import zipfile
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import (APP_NAME, APP_VERSION, CDP_URL, DATA_DIR, DB_PATH, IMAGES_DIR, LOGS_DIR,
                      ROOT, read_settings, write_settings)
from ..db import get_db, now, row_to_dict
from ..security import decrypt, encrypt, mask
from ..services import llm, publisher, review_service

router = APIRouter(prefix="/api", tags=["settings"])

SECRET_FIELDS = {"llm_api_key"}


def _public_settings() -> dict:
    s = read_settings()
    key = decrypt(s.get("llm_api_key", ""))
    s["llm_api_key"] = ""
    s["llm_key_masked"] = mask(key)
    s["llm_key_set"] = bool(key)
    s["llm_configured"] = llm.is_configured()
    return s


@router.get("/settings")
def get_settings():
    return _public_settings()


class SettingsIn(BaseModel):
    patch: dict


@router.put("/settings")
def update_settings(payload: SettingsIn):
    patch = dict(payload.patch or {})
    for f in SECRET_FIELDS:
        if f in patch:
            val = patch[f] or ""
            if "*" in val:
                patch.pop(f)          # 掩码占位，不覆盖原密钥
            else:
                patch[f] = encrypt(val) if val else ""
    # 类型收敛，避免前端传字符串导致后续比较异常
    numeric = {"llm_temperature": float, "llm_timeout": int, "stage2_after_reviews": int,
               "auto_min_samples": int, "auto_window_days": int, "auto_llm_score_threshold": int,
               "auto_min_edit_ratio": float, "publish_retry": int, "publish_interval_sec": float}
    for k, cast in numeric.items():
        if k in patch and patch[k] is not None and patch[k] != "":
            try:
                patch[k] = cast(patch[k])
            except (TypeError, ValueError):
                patch.pop(k)
    if "auto_edit_rate_threshold" in patch:
        try:
            v = float(patch["auto_edit_rate_threshold"])
            patch["auto_edit_rate_threshold"] = v / 100 if v > 1 else v
        except (TypeError, ValueError):
            patch.pop("auto_edit_rate_threshold")
    for k in ("llm_enabled", "auto_publish_enabled", "publish_headless"):
        if k in patch:
            patch[k] = bool(patch[k])
    write_settings(patch)
    return _public_settings()


@router.post("/settings/test-llm")
def test_llm():
    return llm.test_connection()


@router.get("/system/info")
def system_info():
    with get_db() as conn:
        counts = {
            "platforms": conn.execute("SELECT COUNT(*) c FROM platforms").fetchone()["c"],
            "accounts": conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"],
            "drafts": conn.execute("SELECT COUNT(*) c FROM drafts").fetchone()["c"],
            "published": conn.execute("SELECT COUNT(*) c FROM drafts WHERE status='published'").fetchone()["c"],
        }
    return {
        "app": APP_NAME,
        "version": APP_VERSION,
        "playwright": publisher.playwright_available(),
        "cdp_url": CDP_URL,
        "browser_mode": "cdp" if CDP_URL else "local",
        "data_dir": str(DATA_DIR),
        "db_path": str(DB_PATH),
        "db_size": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
        "counts": counts,
        "llm_configured": llm.is_configured(),
        "settings": _public_settings(),
    }


class OpenFolderIn(BaseModel):
    target: str = "data"


@router.post("/system/open-folder")
def open_folder(payload: OpenFolderIn):
    mapping = {"data": DATA_DIR, "logs": LOGS_DIR, "exports": DATA_DIR / "exports", "root": ROOT}
    path = mapping.get(payload.target, DATA_DIR)
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
        return {"ok": True, "path": str(path)}
    except Exception as e:
        return {"ok": False, "path": str(path), "message": str(e)}


@router.get("/logs")
def logs(kind: str = "publish", lines: int = 200):
    if kind != "publish":
        raise HTTPException(400, "不支持的日志类型")
    files = sorted(LOGS_DIR.glob("publish_*.log"))
    if not files:
        return {"content": "（暂无发布日志）", "file": ""}
    latest = files[-1]
    try:
        content = latest.read_text("utf-8", errors="replace").splitlines()[-lines:]
    except Exception as e:
        return {"content": f"读取失败：{e}", "file": latest.name}
    return {"content": "\n".join(content), "file": latest.name}


@router.post("/system/backup")
def backup():
    """生成一致性备份：数据库走 SQLite 备份接口（含 WAL 未落盘数据），并打包图片素材。"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    work = DATA_DIR / f"_backup_{stamp}"
    zip_path = DATA_DIR / f"backup_{stamp}.zip"
    work.mkdir(parents=True, exist_ok=True)
    try:
        # 1) 一致性快照：直接 copy2 会漏掉 WAL 中尚未合并的写入
        src = sqlite3.connect(str(DB_PATH))
        dst = sqlite3.connect(str(work / "app.db"))
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dst.close()
            src.close()
        if check != "ok":
            raise HTTPException(500, f"备份数据库校验失败：{check}")

        for name in ("settings.json", "secret.key"):
            f = DATA_DIR / name
            if f.exists():
                shutil.copy2(f, work / name)

        # 2) 图片素材：缺失会导致备份无法完整还原
        if IMAGES_DIR.exists():
            shutil.copytree(IMAGES_DIR, work / "images", dirs_exist_ok=True)

        manifest = {
            "created_at": now(),
            "app_version": APP_VERSION,
            "db_bytes": (work / "app.db").stat().st_size,
            "images": len([f for f in (work / "images").glob("*") if f.is_file()])
            if (work / "images").exists() else 0,
            "note": "浏览器登录态（data/profiles）体积较大未包含，恢复后需重新扫码登录",
        }
        (work / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8"
        )

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(work.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(work))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"ok": True, "file": str(zip_path), "size": zip_path.stat().st_size}
