@echo off
setlocal
cd /d "%~dp0"
echo Looking for a Python that works...
set "PY="
echo Setup check> setup_check.txt
call :cmd py -3.13
call :cmd py -3.12
call :cmd py -3.11
call :exe "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
call :exe "%USERPROFILE%\miniconda3\python.exe"
call :cmd python
type setup_check.txt
if not defined PY goto nopython
>python_cmd.txt echo %PY%
echo.
echo Using: %PY%
echo Installing what Outreach Studio needs. This is a one-time step.
%PY% -m pip --version >nul 2>&1
if errorlevel 1 %PY% install_pip.py
%PY% -m pip --version
if errorlevel 1 goto bad
%PY% -m pip install -r requirements.txt
if errorlevel 1 goto bad
%PY% -m playwright install chromium
if errorlevel 1 goto nobrowser
echo.
echo Done. Start the app with start.bat
pause
exit /b 0

:cmd
if defined PY exit /b 0
%* check_python.py >> setup_check.txt 2>&1
if not errorlevel 1 set "PY=%*"
exit /b 0

:exe
if defined PY exit /b 0
if not exist %1 exit /b 0
%1 check_python.py >> setup_check.txt 2>&1
if not errorlevel 1 set PY=%1
exit /b 0

:nopython
echo.
echo No working Python was found. Install Python 3.13 from python.org,
echo tick "Add python.exe to PATH", then run setup.bat again.
pause
exit /b 1

:nobrowser
echo.
echo The app is ready: use start.bat. Only the hidden browser for some job portals is missing.
echo Run setup.bat again later to add it.
pause
exit /b 0

:bad
echo.
echo Setup stopped. Read the message above.
pause
exit /b 1
