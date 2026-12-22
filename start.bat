@echo off
setlocal
cd /d "%~dp0"
if not exist python_cmd.txt goto nosetup
set /p PY=<python_cmd.txt
echo Outreach Studio is running. Keep this window open.
%PY% outreach_studio.py 2> start_error.txt
if not errorlevel 1 exit /b 0
echo.
echo The app stopped with this message:
type start_error.txt
pause
exit /b 1

:nosetup
echo Run setup.bat first.
pause
exit /b 1
