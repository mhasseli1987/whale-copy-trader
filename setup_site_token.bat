@echo off
chcp 65001 >nul
rem ذخیرهٔ آدرس سایت و توکن ارسال گزارش در فایل .env
cd /d "%~dp0"

echo این کار دو خط SITE_URL و SITE_REPORT_TOKEN را در فایل .env می‌نویسد.
echo (توکن در فایل .site_report_token کنار پروژه است؛ محتوای آن را کپی کنید.)
echo.
set /p TOKEN=توکن را اینجا بچسبانید و Enter بزنید: 

if "%TOKEN%"=="" (
  echo [خطا] توکن خالی است.
  pause
  exit /b 1
)

set "SITEURL=https://site-d0f7bee781a74daa8e0b02bc11f76aee.freebuff.page"
powershell -NoProfile -Command ^
  "$p = Join-Path (Get-Location) '.env';" ^
  "$lines = @(); if (Test-Path $p) { $lines = @(Get-Content $p -Encoding UTF8 | Where-Object { $_ -notmatch '^(SITE_URL|SITE_REPORT_TOKEN)=' }) };" ^
  "$lines += ('SITE_URL=' + $env:SITEURL);" ^
  "$lines += ('SITE_REPORT_TOKEN=' + $env:TOKEN);" ^
  "Set-Content -Path $p -Value $lines -Encoding UTF8;" ^
  "Write-Host 'ذخیره شد در .env'"

echo.
echo تمام شد. حالا HermesUI.exe (یا run_desktop.bat) را اجرا کنید.
pause
