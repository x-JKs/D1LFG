@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\publish.ps1" -Action Update
set "result=%ERRORLEVEL%"
echo.
if not "%result%"=="0" echo Update failed. Review the message above.
pause
exit /b %result%
