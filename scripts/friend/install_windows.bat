@echo off
REM SD-WAN friend edition: one-click setup for Windows. Double-click this file.
REM Needs Python 3 installed (python.org, tick "Add to PATH").
cd /d "%~dp0"
where python >nul 2>nul || (echo Python not found. Install Python 3 from python.org with "Add to PATH" ticked, then run this again. & pause & exit /b 1)
echo Step 1: one-time questions
python friend_collector.py --setup
if errorlevel 1 (echo Setup failed. & pause & exit /b 1)
set "PYW=pythonw"
where pythonw >nul 2>nul || set "PYW=python"
set "CMD=%PYW% \"%~dp0friend_collector.py\" --exit-at-end"
schtasks /Create /F /TN "SDWAN-Friend-Daily" /SC DAILY /ST 18:00 /TR "%CMD%" >nul
schtasks /Create /F /TN "SDWAN-Friend-Logon" /SC ONLOGON /TR "%CMD%" >nul
if errorlevel 1 (echo Could not create the scheduled tasks. & pause & exit /b 1)
echo.
echo Done. It will start by itself every day at 6pm (or when you log in during 6pm-midnight) and stop at midnight.
echo Keep the laptop plugged in and awake in the evening. Data goes to %USERPROFILE%\sdwan_capture
echo After a few days zip that folder and send it to Suyash. To remove everything run uninstall_windows.bat
pause
