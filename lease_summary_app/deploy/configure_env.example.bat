@echo off
REM ============================================================
REM Legal Companion - one-time machine environment variable setup
REM
REM 1. Copy this file to configure_env.bat (do NOT fill in secrets in
REM    this .example file - it may get shared/reused).
REM 2. Fill in the real values below in your copy.
REM 3. Run configure_env.bat ONCE as Administrator (setx /M requires it).
REM 4. Delete or secure configure_env.bat afterwards - it will contain
REM    real secrets in plain text.
REM 5. Log off/on (or reboot) for Task Scheduler / new processes to see
REM    machine-level vars set this way.
REM ============================================================

REM --- Microsoft Graph app registration (SJ's Azure AD tenant admin) ---
setx LC_GRAPH_TENANT_ID "<fill in>" /M
setx LC_GRAPH_CLIENT_ID "<fill in>" /M
setx LC_GRAPH_CLIENT_SECRET "<fill in>" /M

REM --- Shared with SJ's launch side (must match exactly what SJ signs
REM     launch tokens with / sends as x-service-key) ---
setx SJ_LC_JWT_SECRET "<fill in>" /M
setx LC_DELIVERABLES_API_KEY "<fill in>" /M

REM --- AWS Bedrock credentials ---
REM Either set these two here, OR skip this and use an existing
REM ~/.aws/credentials profile / IAM role instead - boto3's standard
REM credential chain, whichever is already set up on this server.
setx AWS_ACCESS_KEY_ID "<fill in or leave blank if using a profile/IAM role>" /M
setx AWS_SECRET_ACCESS_KEY "<fill in or leave blank if using a profile/IAM role>" /M
setx AWS_DEFAULT_REGION "<fill in - whatever region Bedrock access is provisioned in>" /M

echo.
echo Done. Log off/on (or reboot) before relying on these in Task
echo Scheduler or other new processes.
pause
