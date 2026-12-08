@echo off
chcp 65001 >nul
REM 雙擊啟動 TFT 鐵頭輔助面板，瀏覽器會自動開 http://localhost:8501 ；關掉這個視窗就會停止
cd /d "%~dp0"
"%USERPROFILE%\anaconda3\python.exe" -m streamlit run app.py --server.port 8501 --browser.gatherUsageStats false
pause
