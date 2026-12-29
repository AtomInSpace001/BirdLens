@echo off
rem Saves a copy of the live site's accounts on this computer (README, "Backups"), for Windows' Task
rem Scheduler. If it does not work, the reason opens in Notepad.
cd /d "%~dp0.."
set "LOG=%TEMP%\lebird-backup.log"
venv\Scripts\python.exe manage.py save_backup "%USERPROFILE%\LeBirdBackups" > "%LOG%" 2>&1 || start "" notepad "%LOG%"
