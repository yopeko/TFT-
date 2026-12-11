@echo off
chcp 65001 >nul
REM 更新圖鑑（新海克斯）、海克斯分類、今天的陣容與出裝（大師以上）、海克斯評級，約 20 秒；跑完重新整理面板就會用新資料
REM 每日排程會用「更新資料.bat auto」執行：不會停在 pause，輸出寫到 data\update_log.txt
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
REM Python: prefer the project's .venv, fall back to Anaconda
set PY=".venv\Scripts\python.exe"
if not exist %PY% set PY="%USERPROFILE%\anaconda3\python.exe"
if /i "%~1"=="auto" (
  call :update >> data\update_log.txt 2>&1
  exit /b
)
call :update
pause
exit /b

:update
echo ===== %date% %time% =====
%PY% -m etl.metatft_lookup --refresh
%PY% -m etl.gemini_classify_augments
%PY% -m etl.metatft_comps
%PY% -m etl.opgg_augment_tiers
exit /b
