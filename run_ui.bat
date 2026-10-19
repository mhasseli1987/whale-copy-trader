@echo off
rem Run the Whale Copy-Trading dashboard (UI)
cd /d "%~dp0"
".venv\Scripts\python.exe" -m streamlit run ui\app.py %*
