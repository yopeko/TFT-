@echo off
chcp 65001 >nul
REM 設定 AI 教練用的 Gemini 金鑰（到 https://aistudio.google.com/apikey 免費申請後貼上）
cd /d "%~dp0"
set /p KEY=請貼上你的 Gemini API 金鑰後按 Enter： 
if "%KEY%"=="" (echo 沒有輸入，取消 & pause & exit /b)
if not exist .streamlit mkdir .streamlit
> .streamlit\secrets.toml echo GEMINI_API_KEY = "%KEY%"
echo 已存到 .streamlit\secrets.toml ，重開面板就能用 AI 教練解說
pause
