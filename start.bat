@echo off
rem H.A.V.O.C. launcher: Ollama + WhatsApp bridge + assistant (HUD opens in an Edge app window).
cd /d "%~dp0"
title H.A.V.O.C.

if not exist ".venv\Scripts\python.exe" (
  echo Run setup.ps1 first:  powershell -ExecutionPolicy Bypass -File .\setup.ps1
  pause
  exit /b 1
)

rem Ollama usually runs as a tray app already; start the server if it isn't up.
tasklist /FI "IMAGENAME eq ollama.exe" 2>nul | find /I "ollama.exe" >nul
if errorlevel 1 (
  tasklist /FI "IMAGENAME eq ollama app.exe" 2>nul | find /I "ollama app.exe" >nul
  if errorlevel 1 start "Ollama" /min ollama serve
)

rem WhatsApp bridge in its own minimised window (shows the QR the first time); run.bat restarts it
rem if it ever stops. Skipped if one is already running.
tasklist /V /FI "WINDOWTITLE eq HAVOC WhatsApp bridge*" 2>nul | find /I "cmd.exe" >nul
if errorlevel 1 if exist "whatsapp-bridge\node_modules" (
  start "HAVOC WhatsApp bridge" /min cmd /c "whatsapp-bridge\run.bat"
)
if not exist "whatsapp-bridge\node_modules" (
  echo WhatsApp bridge not installed; run setup.ps1. Continuing without it.
)

:run
".venv\Scripts\python.exe" -m havoc run %*
rem 0 = you quit HAVOC (tray > Quit): stop here.
if not errorlevel 1 exit /b 0
rem 3 = "Restart now" in Connections: relaunch straight away with the new settings.
if errorlevel 3 if not errorlevel 4 goto run
rem Anything else is a crash: HAVOC is meant to be always on, so come back after 10 seconds.
echo HAVOC stopped unexpectedly (code %errorlevel%). Restarting in 10 seconds; close this window to stop.
timeout /t 10 /nobreak >nul
goto run
