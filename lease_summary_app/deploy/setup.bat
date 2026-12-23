@echo off
REM ============================================================
REM Legal Companion - one-time setup on SJ's server
REM Run this once, from this folder, after copying it to
REM C:\Applications\legalcompanion
REM ============================================================

set PYTHON=C:\python315\python.exe
set VENV_DIR=%~dp0venv

if not exist "%PYTHON%" (
    echo ERROR: %PYTHON% not found. Edit this script's PYTHON= line if
    echo Python 3.15 is installed at a different path.
    pause
    exit /b 1
)

REM Create an isolated virtual environment under THIS app's own folder
REM rather than installing packages into C:\python315 directly. This
REM only needs read+execute on C:\python315\python.exe (to create the
REM venv) - it does NOT need write access to the shared system Python's
REM site-packages, which is the most common cause of an "Access is
REM denied" error here on a locked-down/IT-managed Python install.
if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo Creating virtual environment at %VENV_DIR% ...
    "%PYTHON%" -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo ERROR: Could not create the virtual environment using %PYTHON%.
        echo If this failed with "Access is denied", it's most likely one of:
        echo   - This script wasn't run as Administrator / an account with
        echo     at least read+execute on C:\python315\python.exe.
        echo   - Antivirus/EDR is blocking python.exe from running at all -
        echo     check Windows Defender / your AV's block/quarantine log.
        echo   - python.exe has Windows' "blocked" flag from being copied
        echo     from a network share or download - right-click
        echo     C:\python315\python.exe, Properties, check "Unblock" at
        echo     the bottom if present. Or in PowerShell, run:
        echo     Unblock-File C:\python315\python.exe
        pause
        exit /b 1
    )
) else (
    echo Virtual environment already exists at %VENV_DIR% - reusing it.
)

echo.
echo Installing Python dependencies into the virtual environment...
"%VENV_DIR%\Scripts\python.exe" -m pip install -r lease_summary_app\requirements.txt
if errorlevel 1 (
    echo ERROR: pip install failed. See output above.
    pause
    exit /b 1
)

echo.
echo Creating C:\seedJura (secrets/logs/output folder) if missing...
if not exist "C:\seedJura" mkdir "C:\seedJura"
if not exist "C:\seedJura\logs" mkdir "C:\seedJura\logs"
if not exist "C:\seedJura\Summary_Output" mkdir "C:\seedJura\Summary_Output"

echo.
echo Setup complete.
echo.
echo NEXT STEPS (see INSTALL.md for full detail):
echo   1. Set the required environment variables (see INSTALL.md section 2).
echo   2. Test it once by running start.bat directly and confirming it
echo      starts without errors.
echo   3. Wire start.bat into Task Scheduler (or your preferred service
echo      wrapper) so it runs at startup and restarts on failure.
echo   4. Add SJ's reverse-proxy rule: /legal-companion/* -^> http://127.0.0.1:8092
echo.
pause
