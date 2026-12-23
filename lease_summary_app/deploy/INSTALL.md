# Legal Companion - Install on SJ's server

This is a plain Python service, not an installer .exe. Reasoning: this
server already has its own managed Python (3.15) and Tesseract OCR
install, and we are **not** reinstalling or replacing either of those -
this package runs against your existing installs rather than bundling
its own copies of them.

## 0. What's in this package

- `lease_summary_app/` - the application (FastAPI backend + frontend).
- `lease_summary_tool.py`, `redactor.py`, `redaction_whitelist.txt` - three
  modules the app imports that live one level up from `lease_summary_app/`
  (keep them at the same level, don't move them inside it).
- `setup.bat` - one-time dependency install. Creates a `venv\` folder
  here (not present in the zip) with this app's own Python packages,
  separate from the shared `C:\python315` install.
- `start.bat` - starts the service, using that `venv\`. Point Task
  Scheduler at this.
- `configure_env.example.bat` - template for the secrets/config this app
  needs as machine environment variables. Copy it, fill in real values,
  run once, then secure/delete your copy (see its own header comment).
- This file.

## 1. Copy this folder into place

Copy the whole `LegalCompanion\` folder (as-is, keeping the structure
above) to:

    C:\Applications\legalcompanion

## 2. Install dependencies

Run `setup.bat` from inside `C:\Applications\legalcompanion`. It:
- Creates an isolated virtual environment in a new `venv\` folder right
  here (using `C:\python315\python.exe` only to create it - it does
  NOT install anything into the shared system Python).
- Installs this app's Python packages into that `venv\`, not into
  `C:\python315` itself.
- Creates `C:\seedJura`, `C:\seedJura\logs`, and
  `C:\seedJura\Summary_Output` if they don't already exist (used for
  logs and saved output; separate from the app's own install location).

If Python 3.15 is actually somewhere other than `C:\python315`, edit the
`set PYTHON=` line at the top of `setup.bat` first (`start.bat` doesn't
need editing - it always uses the `venv\` this creates).

**If this fails with "Access is denied":** see the troubleshooting entry
in section 4 below - it's almost always a permissions issue, not a bug,
and this venv-based setup already avoids the most common cause (writing
into the shared `C:\python315` install).

## 3. Set required configuration (secrets)

Copy `configure_env.example.bat` to `configure_env.bat`, fill in the real
values, run it once **as Administrator**, then secure or delete your
filled-in copy (it contains plaintext secrets). Required values:

| Variable | What it is | Source |
|---|---|---|
| `LC_GRAPH_TENANT_ID` | Azure AD tenant ID | SJ's tenant admin |
| `LC_GRAPH_CLIENT_ID` | Graph app registration client ID | SJ's tenant admin |
| `LC_GRAPH_CLIENT_SECRET` | Graph app registration client secret | SJ's tenant admin |
| `SJ_LC_JWT_SECRET` | Signs/verifies the launch token from SJ's app | Shared secret - must match what SJ's launch side uses |
| `LC_DELIVERABLES_API_KEY` | Sent by SJ as `x-service-key` when polling for finished output | Shared secret - must match what SJ's polling side sends |
| AWS credentials | Bedrock access (`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`, or an existing `~/.aws/credentials` profile, or an IAM role) | Whatever's already set up on this server |

`TESSERACT_CMD` is **already set inside `start.bat`** (`C:\OCR`,
confirmed with SJ) - nothing to do for that one unless the OCR install
location ever changes.

Log off/on (or reboot) after running `configure_env.bat` so Task
Scheduler and other new processes pick up the machine-level variables.

## 4. Test it manually before wiring up auto-start

From `C:\Applications\legalcompanion`, double-click (or run from a
terminal) `start.bat`. You should see Uvicorn log lines ending with:

    Uvicorn running on http://127.0.0.1:8092

Leave it running and, from the same machine, open
`http://127.0.0.1:8092/api/agreement-types` in a browser - it should
return JSON listing `lease` and `psa`. Ctrl+C to stop it once confirmed.

If something's missing, the startup log or the first real request will
say so. Common first-run issues and what they mean:

- `AWS credentials not found` / `Could not reach AWS Bedrock after
  several attempts` - an AWS credential or network issue, not a bug in
  this app. Re-check section 3.
- `Graph tenant ID not found` (or client ID/secret) - one of the three
  Graph values from section 3 wasn't set, or wasn't picked up yet
  (needs a logoff/reboot after `setx`).
- `This is a scanned PDF that requires OCR, but Tesseract is not
  installed on this machine` - `TESSERACT_CMD` isn't resolving. Confirm
  `C:\OCR\tesseract.exe` actually exists on this machine; if OCR ever
  gets reinstalled somewhere else, update the `TESSERACT_CMD` line in
  `start.bat`.
- `Access is denied` running `setup.bat` or `start.bat` - a Windows
  permissions issue, not a code bug. In order of likelihood:
  1. Run the script as Administrator. `setup.bat` creating the `venv\`
     folder and writing into it needs write access to
     `C:\Applications\legalcompanion` itself (not to `C:\python315`,
     by design) - if even that's restricted, elevate.
  2. `python.exe` may have Windows' "blocked" flag if it arrived via a
     network copy/download. In PowerShell:
     `Unblock-File C:\python315\python.exe`.
  3. Antivirus/EDR blocking `python.exe` outright - check Windows
     Defender's (or your AV's) protection/block history.
  4. If running under Task Scheduler with a specific service account,
     confirm that account has at least read+execute on
     `C:\python315\python.exe` and full control over
     `C:\Applications\legalcompanion`.

## 5. Keep it running (auto-start + restart on failure)

No extra software needed - use Task Scheduler:

1. Create a new Task (not a Basic Task, so restart-on-failure settings
   are available).
2. Trigger: "At startup".
3. Action: run `start.bat`, with "Start in" set to
   `C:\Applications\legalcompanion`.
4. General tab: "Run whether user is logged on or not", and whichever
   service account SJ's ops normally uses for background processes.
5. Settings tab: enable "If the task fails, restart every: 1 minute",
   with enough restart attempts to cover a transient reboot/blip.

(NSSM or another real Windows-service wrapper works too if SJ's ops
prefers that pattern over Task Scheduler - the command to wrap is just
`start.bat`, or the `python.exe -m uvicorn ...` line inside it directly.)

## 6. Reverse proxy

Add SJ's existing reverse-proxy rule:

    https://seedjura.com/legal-companion/*  ->  http://127.0.0.1:8092

(Port 8092 is what `start.bat` binds to - this matches what SJ's own
build docs already describe as the default for this reverse-proxy rule.)

## 7. Updating later

To ship a code update: stop the service (Task Scheduler: disable/end
the task, or just stop the process), replace the files under
`C:\Applications\legalcompanion` with the new version (same structure),
start it again. No reinstall of Python/Tesseract/dependencies needed
unless `requirements.txt` changed - if it did, re-run `setup.bat`.
