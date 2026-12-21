@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 文澜 · 多平台内容发布工作台

if exist ".venv\Scripts\python.exe" goto deps

echo [1/3] 正在创建独立运行环境...
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m venv .venv
) else (
  python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo [错误] 未找到 Python 3.10 或更高版本。
  echo 请到 https://www.python.org/downloads/ 安装，安装时勾选 Add Python to PATH。
  echo.
  pause
  exit /b 1
)

:deps
if exist ".venv\.deps_ok" goto launch
echo [2/3] 首次运行，正在安装依赖（约 1-2 分钟）...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q
if errorlevel 1 (
  echo [错误] 基础依赖安装失败，请检查网络后重试。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements-desktop.txt -q
if errorlevel 1 echo [提示] 桌面窗口组件安装失败，程序将以浏览器模式运行。
echo ok> ".venv\.deps_ok"

:launch
echo [3/3] 启动程序...
".venv\Scripts\python.exe" launcher.py %*
pause
