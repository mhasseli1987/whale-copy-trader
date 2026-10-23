@echo off
rem Hermes - repair Python environment: fresh .venv + full install + verify
cd /d "%~dp0"
setlocal

echo ============================================
echo   Repairing Python environment
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [FAIL] python was not found on this computer.
  echo        Install Python 3.12 from python.org, then run this file again.
  pause
  exit /b 1
)
for /f "delims=" %%v in ('python --version 2^>^&1') do set PYVER=%%v
echo Found: %PYVER%

echo.
echo [1/4] Removing old .venv ...
if exist ".venv" rmdir /s /q ".venv" 2>nul
if exist ".venv" (
  echo [FAIL] Could not delete .venv - it is still in use.
  echo        Close the black run_workflow window first, then run this file again.
  pause
  exit /b 1
)

echo [2/4] Creating fresh .venv ...
python -m venv ".venv"
if not exist ".venv\Scripts\python.exe" (
  echo [FAIL] Creating the virtual environment failed.
  pause
  exit /b 1
)

echo [3/4] Upgrading pip ...
".venv\Scripts\python.exe" -m pip install --upgrade pip

echo.
echo [4/4] Installing packages - takes 5 to 10 minutes, please wait ...
".venv\Scripts\python.exe" -m pip install --no-cache-dir --retries 10 --timeout 60 -r requirements.txt
if errorlevel 1 (
  echo.
  echo Attempt 1 failed. Retrying with the official PyPI index ...
  ".venv\Scripts\python.exe" -m pip install --no-cache-dir --retries 10 --timeout 60 --index-url https://pypi.org/simple -r requirements.txt
)
if errorlevel 1 (
  echo.
  echo Attempt 2 failed. Retrying with preferred binary wheels ...
  ".venv\Scripts\python.exe" -m pip install --no-cache-dir --retries 10 --timeout 60 --prefer-binary -r requirements.txt
)
if errorlevel 1 (
  echo.
  echo [FAIL] Installation failed 3 times.
  echo        Scroll up, copy the error text, and send it to the agent.
  pause
  exit /b 1
)

echo.
echo Verifying critical packages ...
".venv\Scripts\python.exe" -c "import pydantic, pydantic_core, orjson, greenlet, bitarray, sqlalchemy, aiosqlite, eth_account, streamlit, websockets, yaml, dotenv, loguru, pandas, numpy; print('VERIFY OK')"
if errorlevel 1 (
  echo.
  echo [FAIL] Install finished but a package is still broken.
  echo        Copy this window's text and send it to the agent.
  pause
  exit /b 1
)

echo.
echo ============================================
echo  [OK] Environment fixed successfully.
echo  Now double-click run_workflow.bat
echo ============================================
pause
exit /b 0
