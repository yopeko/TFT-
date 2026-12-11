@echo off
chcp 65001 >nul
REM 雙擊啟動 TFT 鐵頭輔助面板，瀏覽器會自動開 http://localhost:8501 ；關掉這個視窗就會停止
REM Python: prefer the project's .venv, fall back to Anaconda
cd /d "%~dp0"
set PY=".venv\Scripts\python.exe"
if not exist %PY% set PY="%USERPROFILE%\anaconda3\python.exe"
if not exist %PY% goto nopython
%PY% -m streamlit run app.py --server.port 8501 --browser.gatherUsageStats false
pause
exit /b

:nopython
echo Python not found. Create .venv in this folder and install requirements.txt first.
pause
exit /b 1
