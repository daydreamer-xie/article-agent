# 文澜 · Docker 部署说明

> 适用版本：1.0.0 起。本文面向把本机桌面工具迁移到**单人使用的容器服务**的场景。
> 文澜没有多用户体系，容器化只解决「运行位置」问题，不引入账号与权限模型。

## 一、架构与取舍

```
Windows 主机                         Docker 容器
┌──────────────────────┐            ┌──────────────────────────┐
│ Edge（专用 profile） │◀── CDP ──▶ │ FastAPI + 原生 JS 前端   │
│ 已扫码登录各平台后台 │  :9222     │ 发布引擎 / 审核 / 数据库 │
└──────────────────────┘            └────────────┬─────────────┘
                                                 │ 挂载 ./data
                                                 ▼
                                    数据库 / 设置 / 密钥 / 图片 / 日志
```

- **为什么用 CDP**：平台登录态保存在浏览器 profile 里。Windows Edge 的 profile 不能直接复制到 Linux Chromium（加密密钥与格式不兼容）。通过 CDP 接管主机上已登录的 Edge，可以零迁移复用登录态。
- **为什么镜像不装 Chromium**：CDP 模式不需要本地浏览器，省去约 150 MB 下载与相应系统依赖。若要在容器内独立运行浏览器，见第六节。
- **半自动模式在容器内受限**：富文本剪贴板写入是 Windows API，容器内不可用。容器部署应使用自动发布（CDP）或仅做内容处理。

## 二、主机准备（Windows）

1. 完全退出已打开的 Edge（或必须使用独立 profile，否则新参数不会生效）。
2. 用专用用户目录启动带调试端口的 Edge：

   ```bat
   "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" ^
     --remote-debugging-port=9222 ^
     --user-data-dir="C:\wenlan-edge-profile" ^
     --no-first-run
   ```

   调试端口默认只监听 `127.0.0.1`，不要改成 `0.0.0.0`，否则任何主机都能控制浏览器。

3. 在这个 Edge 窗口里访问各平台后台并完成一次扫码登录。此后登录态保存在 `C:\wenlan-edge-profile`，容器重启不影响。

## 三、启动容器

```bash
cp .env.example .env        # 修改 WENLAN_API_TOKEN
docker compose up -d --build
```

浏览器访问 `http://localhost:8765`。首次打开会弹出 HTTP Basic 登录框：**用户名任意，密码为 `WENLAN_API_TOKEN`**。

> 若 docker compose 版本较旧不支持 `host-gateway`，Windows Docker Desktop 本身已提供 `host.docker.internal` 解析，可删除 compose 中的 `extra_hosts` 段。

## 四、环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `WENLAN_DATA_DIR` | `/app/data` | 数据目录，需挂载持久化 |
| `WENLAN_HOST` | `0.0.0.0` | 监听地址，容器必须 `0.0.0.0` |
| `WENLAN_PORT` | `8765` | 监听端口 |
| `WENLAN_API_TOKEN` | 空 | 非空即启用 Basic 鉴权；**暴露到局域网前必须设置** |
| `WENLAN_CDP_URL` | 空 | CDP 端点，如 `http://host.docker.internal:9222` |
| `WENLAN_BROWSER_CHANNEL` | 空 | 本地浏览器通道；CDP 模式下无效 |
| `WENLAN_PUBLISH_HEADLESS` | `true` | 本地浏览器是否无头；CDP 模式下由主机窗口决定 |
| `WENLAN_PUBLISH_MODE` | `auto` | `auto` / `semi` |
| `WENLAN_AUTO_PUBLISH_ENABLED` | `false` | 阶段三自动发布总开关，建议保持关闭直到人工校准完成 |
| `WENLAN_LOG_LEVEL` | `warning` | uvicorn 日志级别 |

环境变量优先级高于 `data/settings.json`，因此容器内修改「发布参数」中的浏览器通道不会生效，界面会明确提示由环境变量接管。

## 五、数据卷与备份

- `./data` 包含 `app.db`、`settings.json`、`secret.key`、`images/`、`logs/`、`exports/`。
- `secret.key` 用于加密大模型 API Key；**丢失后已保存的密钥无法解密**，需重新填写。
- `profiles/` 在 CDP 模式下不再使用（登录态在 Windows 主机 profile 中）。
- 备份：界面右上角「备份数据」调用 SQLite 一致性快照接口，生成包含数据库、设置、密钥与图片的 zip。CDP 模式的登录态仍需第六节之外的主机 profile 备份。

## 六、容器内独立浏览器（可选）

若不希望依赖 Windows 主机：

1. 在 `.env` 中把 `WENLAN_CDP_URL` 设为空；
2. 进入容器安装浏览器与依赖：`docker exec -it wenlan python -m playwright install --with-deps chromium`；
3. 将 `WENLAN_BROWSER_CHANNEL` 留空，`WENLAN_PUBLISH_HEADLESS` 设为 `false`；
4. 扫码登录需要图形界面。容器本身无 GUI，需额外接入 VNC/noVNC，或改为「主机登录 → 导出 storage_state → 容器内导入」。该路径复杂度明显更高，单人部署优先推荐 CDP 方案。

## 七、验证与排障

```bash
docker compose logs -f wenlan
curl http://localhost:8765/api/health          # 不需要鉴权
docker compose exec wenlan python -c "from backend.app import app; print('ok')"
```

界面「发布中心」顶部会显示发布前置校验结果。常见阻断项：

- `no_playwright`：镜像未安装 Playwright 包，重建镜像即可。
- `bundled_chromium`：未配置 CDP 且未安装 Chromium，按第六节处理。
- `empty_body`：草稿正文为空，回到草稿详情补全。
- `no_steps`：平台未配置发布步骤，在「平台管理」中补充。

发布失败时查看 `data/logs/publish_YYYYMM.log` 与 `data/logs/screenshots/` 下的失败截图。CDP 模式下截图来自主机浏览器页面，仍会写入容器日志目录。

## 八、安全边界

1. 不要把 8765 端口直接映射到公网；如需外网访问，前置反向代理并启用 HTTPS。
2. CDP 端口只监听 `127.0.0.1`；容器通过 `host.docker.internal` 访问，不对外暴露。
3. `WENLAN_API_TOKEN` 是共享口令，不是多用户账号体系；适合个人或可信局域网。
4. `data/` 含明文文章、加密密钥和平台登录态凭据（主机侧），请按敏感数据管理。
