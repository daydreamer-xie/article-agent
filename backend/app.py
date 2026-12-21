"""FastAPI 应用入口。"""
from __future__ import annotations

import base64
import hmac
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from .config import API_TOKEN, APP_NAME, APP_VERSION, IMAGES_DIR, ROOT
from .db import init_db
from .routers import accounts, articles, drafts, platforms, settings, stats
from .services import publisher, review_service


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    # 修复上次进程中断留下的「发布中 / 审核中」中间态，再补投未处理的待审稿
    try:
        publisher.recover_stale()
        review_service.recover_stale()
        review_service.resume_pending()
    except Exception:
        pass
    yield


app = FastAPI(title=APP_NAME, version=APP_VERSION, docs_url="/api/docs", redoc_url=None, lifespan=lifespan)


class BasicAuthMiddleware(BaseHTTPMiddleware):
    """容器部署时的轻量鉴权：用 WENLAN_API_TOKEN 作为 HTTP Basic 密码。

    桌面模式默认不启用（token 为空），不影响原有体验。健康检查放行，供
    Docker healthcheck 使用；其余接口与静态资源均需鉴权，浏览器只弹一次登录框。
    """

    def __init__(self, app, token: str):
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/api/health":
            return await call_next(request)
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("basic "):
            return self._deny()
        try:
            decoded = base64.b64decode(header[6:]).decode("utf-8")
            _user, password = decoded.split(":", 1)
        except Exception:
            return self._deny()
        if not hmac.compare_digest(password, self._token):
            return self._deny()
        return await call_next(request)

    @staticmethod
    def _deny() -> JSONResponse:
        return JSONResponse(
            {"detail": "需要鉴权：用户名任意，密码为 WENLAN_API_TOKEN"},
            status_code=401,
            # HTTP 头必须是 latin-1，realm 只能用 ASCII；中文提示放在 JSON body 里
            headers={"WWW-Authenticate": 'Basic realm="wenlan", charset="UTF-8"'},
        )


if API_TOKEN:
    app.add_middleware(BasicAuthMiddleware, token=API_TOKEN)

app.include_router(platforms.router)
app.include_router(accounts.router)
app.include_router(articles.router)
app.include_router(drafts.router)
app.include_router(settings.router)
app.include_router(stats.router)

FRONTEND = ROOT / "frontend"
app.mount("/media", StaticFiles(directory=str(IMAGES_DIR)), name="media")
app.mount("/assets", StaticFiles(directory=str(FRONTEND)), name="assets")


@app.get("/api/health")
def health():
    return {"ok": True, "app": APP_NAME, "version": APP_VERSION}


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content={"detail": f"服务异常：{exc}"})


@app.get("/")
def index():
    return FileResponse(str(FRONTEND / "index.html"))


@app.get("/favicon.ico")
def favicon():
    icon = FRONTEND / "favicon.svg"
    if icon.exists():
        return FileResponse(str(icon))
    return JSONResponse(status_code=404, content={})
