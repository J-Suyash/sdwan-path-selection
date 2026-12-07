@echo off
schtasks /Delete /F /TN "SDWAN-Friend-Daily" >nul 2>nul
schtasks /Delete /F /TN "SDWAN-Friend-Logon" >nul 2>nul
taskkill /F /IM pythonw.exe >nul 2>nul
echo Removed the scheduled tasks. Your data folder %USERPROFILE%\sdwan_capture is untouched; delete it if you want.
pause
