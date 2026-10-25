@echo off
chcp 65001 >nul
rem شروع تازه: پرتفوی paper فعلی کنار گذاشته می‌شود و با ۱۰۰ دلار از نو شروع می‌شود.
cd /d "%~dp0"

echo این کار پرتفوی paper فعلی را (با یک نسخهٔ پشتیبان) کنار می‌گذارد
echo و ایجنت از سرمایهٔ ۱۰۰ دلار شروع می‌کند.
echo.
set /p ANSWER=ادامه می‌دهید؟ (y/N) 
if /i not "%ANSWER%"=="y" (
  echo لغو شد.
  pause
  exit /b 0
)

if exist "data\whale_agent.db" (
  if exist "data\whale_agent.db.bak" del /q "data\whale_agent.db.bak"
  move /y "data\whale_agent.db" "data\whale_agent.db.bak" >nul
  echo نسخهٔ قبلی: data\whale_agent.db.bak
)
if exist "data\whale_agent.db-journal" del /q "data\whale_agent.db-journal"
if exist "state\agent_status.json" del /q "state\agent_status.json"

echo.
echo آماده است. حالا HermesUI.exe را اجرا کنید.
pause
