"""全局配置与路径管理。"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

APP_NAME = "文澜 · 多平台内容发布工作台"
APP_VERSION = "1.0.0"

ROOT = Path(__file__).resolve().parent.parent
# 允许用 WENLAN_DATA_DIR 指定数据目录：便于测试隔离与便携部署，默认仍是项目内 data/
DATA_DIR = Path(os.environ.get("WENLAN_DATA_DIR") or (ROOT / "data")).resolve()
DB_PATH = DATA_DIR / "app.db"
IMAGES_DIR = DATA_DIR / "images"
PROFILES_DIR = DATA_DIR / "profiles"
LOGS_DIR = DATA_DIR / "logs"
EXPORT_DIR = DATA_DIR / "exports"
KEY_PATH = DATA_DIR / "secret.key"
SETTINGS_FILE = DATA_DIR / "settings.json"

# ---------- 部署环境变量 ----------
# 桌面模式不设置这些变量也能正常工作；容器部署通过它们覆盖运行时行为。
CDP_URL = (os.environ.get("WENLAN_CDP_URL") or "").strip()  # 连接 Windows 已登录 Edge 的 CDP 端点
API_TOKEN = os.environ.get("WENLAN_API_TOKEN") or ""        # 非空时启用 HTTP Basic 鉴权
HOST = os.environ.get("WENLAN_HOST") or "127.0.0.1"         # 桌面模式固定 127.0.0.1，容器设 0.0.0.0
PORT = int(os.environ.get("WENLAN_PORT") or 8765)
LOG_LEVEL = os.environ.get("WENLAN_LOG_LEVEL") or "warning"

for _d in (DATA_DIR, IMAGES_DIR, PROFILES_DIR, LOGS_DIR, EXPORT_DIR):
    _d.mkdir(parents=True, exist_ok=True)

_lock = threading.RLock()

DEFAULT_SETTINGS: dict = {
    # ---------- 大模型（OpenAI 兼容协议） ----------
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_model": "deepseek-chat",
    "llm_api_key": "",          # 加密存储
    "llm_temperature": 0.4,
    "llm_timeout": 120,
    "llm_enabled": False,

    # ---------- 审核机制 ----------
    "review_stage": "human",            # human | hybrid | auto
    "stage2_after_reviews": 20,         # 人工审核满 N 篇后进入混合审核
    "auto_edit_rate_threshold": 0.05,   # 人工修改率低于 5%
    "auto_min_samples": 10,             # 统计窗口内最少样本数
    "auto_window_days": 30,             # 统计窗口（天）
    "auto_min_edit_ratio": 0.01,        # 单篇改动低于该比例视为措辞微调，不计入实质修改
    "auto_metrics_mode": "substantive", # substantive=按实质修改统计 | any=任一处改动即计入
    "auto_llm_score_threshold": 85,     # 纯大模型审核通过分
    "auto_publish_enabled": False,      # 自动发布总开关（安全阀）
    "review_prompt_extra": "",          # 追加审核要求

    # ---------- 发布 ----------
    "publish_headless": False,
    "publish_retry": 2,
    "publish_interval_sec": 5,
    "browser_channel": "msedge",        # 复用系统 Edge，避免下载 Chromium
    "publish_mode": "auto",             # auto | semi（半自动：打开编辑器并复制内容）

    # ---------- 其他 ----------
    "theme": "light",
}


# 环境变量覆盖设置文件：容器部署时不必挂载 settings.json 即可切换发布模式/浏览器。
# 注意：空字符串也是合法值（例如 WENLAN_BROWSER_CHANNEL="" 表示使用内置 Chromium）。
ENV_SETTINGS: dict[str, tuple[str, Any]] = {
    "browser_channel": ("WENLAN_BROWSER_CHANNEL", str),
    "publish_mode": ("WENLAN_PUBLISH_MODE", str),
    "publish_headless": ("WENLAN_PUBLISH_HEADLESS", bool),
    "auto_publish_enabled": ("WENLAN_AUTO_PUBLISH_ENABLED", bool),
}


def _env_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def read_settings() -> dict:
    with _lock:
        data = dict(DEFAULT_SETTINGS)
        if SETTINGS_FILE.exists():
            try:
                data.update(json.loads(SETTINGS_FILE.read_text("utf-8")))
            except Exception:
                pass
        for key, (env_name, cast) in ENV_SETTINGS.items():
            if env_name not in os.environ:
                continue
            raw = os.environ[env_name]
            try:
                data[key] = _env_bool(raw) if cast is bool else cast(raw)
            except Exception:
                pass
        return data


def write_settings(patch: dict) -> dict:
    with _lock:
        data = read_settings()
        data.update(patch or {})
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        return data


def get_setting(key: str, default=None):
    return read_settings().get(key, default)
