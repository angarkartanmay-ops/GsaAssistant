@echo off
rem Keeps the WhatsApp bridge running: if it ever stops, it's back 5 seconds later.
cd /d "%~dp0"
:loop
node index.js
echo WhatsApp bridge stopped; restarting in 5 seconds.
timeout /t 5 /nobreak >nul
goto loop
