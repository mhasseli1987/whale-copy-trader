@echo off
chcp 65001 >nul
rem اجرای اپ دسکتاپ بدون ساخت EXE (برای تست)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [خطا] پوشه .venv پیدا نشد. اول fix_venv.bat را اجرا کنید.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" desktop\app.py %*
pause
