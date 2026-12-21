@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 安装自动发布组件

if not exist ".venv\Scripts\python.exe" (
  echo 请先双击运行 run.bat 完成基础环境安装，再执行本脚本。
  pause
  exit /b 1
)

echo 正在安装 Playwright 自动化组件...
".venv\Scripts\python.exe" -m pip install -r requirements-automation.txt
if errorlevel 1 (
  echo.
  echo [错误] 安装失败，请检查网络或使用国内镜像：
  echo .venv\Scripts\python.exe -m pip install playwright -i https://pypi.tuna.tsinghua.edu.cn/simple
  pause
  exit /b 1
)

echo.
echo 正在准备系统 Edge 浏览器驱动（无需下载完整 Chromium）...
".venv\Scripts\python.exe" -m playwright install msedge

echo.
echo 安装完成。请重新运行 run.bat 启动程序。
pause
