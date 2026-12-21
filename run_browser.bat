@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 请先运行 run.bat 完成环境安装。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" launcher.py --browser
pause
