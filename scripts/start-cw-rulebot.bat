@echo off
setlocal
rem hsr-currency-wars-agent (custom/rulebot): single-folder launcher (in-process RuleBot, no port 18202)
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
chcp 65001 >nul
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "CWAGENT_HOME=%ROOT%"
set "PYTHONPATH=%ROOT%\src"
set "RULEBOT_TEMP_QUESTS=%ROOT%\data\temp_quests.json"
set "RULEBOT_LOG_PATH=%ROOT%\data\rulebot.log"
set "PYTHONIOENCODING=utf-8"
cd /d "%ROOT%"
title hsr-currency-wars-agent (RuleBot) - http://127.0.0.1:8770
echo ============================================================
echo   hsr-currency-wars-agent (custom/rulebot)
echo   Project dir: %ROOT%
echo   Web UI:      http://127.0.0.1:8770
echo   (in-process RuleBot, no standalone rule_server.py needed)
echo ============================================================
"%ROOT%\python\python.exe" -X utf8 -m cwagent serve
pause
