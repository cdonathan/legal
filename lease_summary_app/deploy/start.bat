@echo off
REM ============================================================
REM Legal Companion - start the service
REM Run this directly to test, or point Task Scheduler at it to
REM run automatically at system startup. See INSTALL.md.
REM ============================================================

set PYTHON=C:\python315\python.exe

REM Tesseract OCR - confirmed with SJ: tesseract.exe sits directly in
REM C:\OCR, so this is correct as-is. If that ever changes, update this
REM one line (or set TESSERACT_CMD as a permanent machine env var instead
REM and delete this line).
set TESSERACT_CMD=C:\OCR

REM The rest of the required configuration (Graph credentials,
REM SJ_LC_JWT_SECRET, LC_DELIVERABLES_API_KEY, AWS credentials) is NOT
REM set here - those are secrets and don't belong in a script that's part
REM of this package. They must already be set as permanent machine
REM environment variables (see configure_env.example.bat + INSTALL.md
REM section 2) before this will fully work. Missing ones cause failures
REM at request-time, not at startup - see INSTALL.md section 4 for what
REM each failure looks like.

cd /d "%~dp0lease_summary_app"
"%PYTHON%" -m uvicorn app:app --host 127.0.0.1 --port 8092 --log-level info
