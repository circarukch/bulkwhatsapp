@echo off
title EVGoBus WhatsApp
cd /d "%~dp0"

rem ---- find Python -------------------------------------------------------
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
    where python >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY goto nopython

rem ---- first run: create a private Python environment --------------------
if not exist ".venv\Scripts\python.exe" (
    echo First run: setting up. This takes a minute...
    %PY% -m venv .venv || goto error
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto error

rem ---- settings file -------------------------------------------------------
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo.
    echo A settings file called .env was created and will open in Notepad.
    echo Fill in ADMIN_EMAIL and ADMIN_PASSWORD at least, save it, close Notepad,
    echo then double-click start.bat again.
    notepad ".env"
    pause
    exit /b
)

rem ---- run -----------------------------------------------------------------
set "LOCAL_ONLY=1"
echo.
echo EVGoBus WhatsApp is running at http://localhost:8000
echo Keep this window open. Closing it stops sending (it resumes when you start again).
echo.
start "" cmd /c "timeout /t 4 >nul & start http://localhost:8000"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
exit /b

:nopython
echo Python is not installed.
echo Install Python 3.12 or newer from https://www.python.org/downloads/windows/
echo and tick "Add python.exe to PATH" during setup. Then run start.bat again.
pause
exit /b 1

:error
echo.
echo Setup failed. Check your internet connection. If it keeps failing, reinstall
echo Python from python.org with "Add python.exe to PATH" ticked.
pause
exit /b 1
