@echo off
rem Starts SweepPilot (a console window shows the log; use the desktop shortcut for no console).
cd /d "%~dp0"
".venv\Scripts\python.exe" -m sweeppilot
if errorlevel 1 pause
