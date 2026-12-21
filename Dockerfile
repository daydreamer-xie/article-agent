# 文澜 · 容器部署镜像
#
# 设计取舍：
# 1) 只安装 Playwright Python 包，不下载 Chromium —— 容器默认通过 CDP 复用
#    Windows 主机已登录的 Edge，镜像体积与启动时间都显著更小。
# 2) 若要在容器内使用独立浏览器，可执行：
#    docker exec -it wenlan python -m playwright install --with-deps chromium
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    WENLAN_DATA_DIR=/app/data \
    WENLAN_HOST=0.0.0.0 \
    WENLAN_PORT=8765 \
    WENLAN_BROWSER_CHANNEL= \
    WENLAN_PUBLISH_HEADLESS=true

WORKDIR /app

COPY requirements.txt requirements-automation.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-automation.txt \
    && rm -rf /root/.cache/pip

COPY backend ./backend
COPY frontend ./frontend
COPY launcher.py README.md ./

RUN useradd -m -u 10001 wenlan \
    && mkdir -p /app/data \
    && chown -R wenlan:wenlan /app

USER wenlan

VOLUME ["/app/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3)"

CMD ["python", "-m", "uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8765", "--log-level", "warning"]
