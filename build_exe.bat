@echo off
chcp 65001 >nul
rem ساخت فایل اجرایی HermesUI.exe از اپ دسکتاپ
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [خطا] پوشه .venv پیدا نشد. اول fix_venv.bat را اجرا کنید.
  pause
  exit /b 1
)

echo === نصب PyInstaller (فقط بار اول) ===
".venv\Scripts\python.exe" -m pip install --upgrade pyinstaller || goto :fail

echo === ساخت EXE (۳ تا ۵ دقیقه) ===
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --onefile --name HermesUI ^
  --paths workflow --hidden-import yaml ^
  --add-data "desktop\index.html;desktop" ^
  desktop\app.py || goto :fail

copy /y "dist\HermesUI.exe" "HermesUI.exe" >nul
echo.
echo === تمام شد ===
echo فایل ساخته شد: %cd%\HermesUI.exe
echo روی آن دابل‌کلیک کنید تا UI باز شود.
pause
exit /b 0

:fail
echo.
echo [خطا] ساخت EXE ناموفق بود. متن خطای بالا را بفرستید.
pause
exit /b 1
