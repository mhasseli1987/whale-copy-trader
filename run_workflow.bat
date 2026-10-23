@echo off
rem Hermes — paper agent + 6-hourly email reports (workflow)
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pip install -q "sqlalchemy[asyncio]" >nul 2>&1
".venv\Scripts\python.exe" workflow\report_workflow.py %*
