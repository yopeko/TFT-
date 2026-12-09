@echo off
chcp 65001 >nul
REM 雙擊啟動 TFT 鐵頭輔助面板，瀏覽器會自動開 http://localhost:8501 ；關掉這個視窗就會停止
cd /d "%~dp0"
REM 專案資料夾裡有 .venv 就用它，沒有才用 Anaconda
set PY="%USERPROFILE%\anaconda3\python.exe"
if exist ".venv\Scripts\python.exe" set PY=".venv\Scripts\python.exe"
%PY% -m streamlit run app.py --server.port 8501 --browser.gatherUsageStats false
pause
