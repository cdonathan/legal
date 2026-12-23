@echo off
REM ============================================================
REM Legal Companion - one-time setup on SJ's server
REM Run this once, from this folder, after copying it to
REM C:\Applications\legalcompanion
REM ============================================================

set PYTHON=C:\python315\python.exe

if not exist "%PYTHON%" (
    echo ERROR: %PYTHON% not found. Edit this script's PYTHON= line if
    echo Python 3.15 is installed at a different path.
    pause
    exit /b 1
)

echo Installing Python dependencies with %PYTHON% ...
"%PYTHON%" -m pip install -r lease_summary_app\requirements.txt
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
