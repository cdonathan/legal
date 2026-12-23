# redact — SeedJura Agreement Summary / Legal Companion

**Start here if you're picking this repo back up in a new session.** This file
describes the current state of the project, not a fixed spec — keep it
updated as things change.

## What's actually live here

The live product is **`lease_summary_app/`** — a FastAPI app (branded
"SeedJura Agreement Summary") that takes a lease or PSA (PDF/DOCX), extracts
every key term with AI, verifies it against the source text, and populates a
Word template. It runs single-file or multi-file (merging an original lease
with all its amendments, tracking history).

- Full pipeline/architecture detail: `lease_summary_app/SUMMARY_APP.md`
  (read this — and the session summaries it points to — before changing
  extraction behavior; real bugs were found and fixed against real leases).
- Run it: `cd lease_summary_app && python launcher.py` (opens a local web
  server + browser). Packaged as a standalone exe via `build_exe.py`.
- AI backend: migrated from OpenAI to **AWS Bedrock**, `us-east-1` —
  `engine.py`'s function/variable names still say "openai" in places;
  that's a naming leftover, not a dual-backend setup. As of 2026-12-21,
  **two models, two roles**:
  - **Claude Sonnet 4.6** (`BEDROCK_MODEL_ID`) — reading/extraction (every
    call site except the one below). Moved off Sonnet 4.5 on 2026-12-20
    after Bedrock started denying it as provider-legacy/inactive
    (confirmed live during the Legal Companion end-to-end test). Sonnet
    5.5 would be preferred if this account's Bedrock model access for it
    is ever actually granted (confirmed as of 2026-12-20: accepting the
    AWS Marketplace EULA is NOT sufficient by itself - still
    `AccessDeniedException` after acceptance; needs AWS-side provisioning
    beyond self-service, per the error's own "contact AWS Sales" text).
  - **Amazon Ergo 1.0** (`BEDROCK_REASONING_MODEL_ID`) — the interpretation
    pass only (`interpret_fields`/`_interpret_batch`). A reasoning model
    (released 2026-12-01): its response includes a deliberately
    redacted/encrypted reasoning block alongside the real answer's plain
    text block, and it rejects the `temperature` inferenceConfig field
    outright - both handled generically in `_call_openai_with_retry`
    (find any content block with a `text` key rather than assuming
    `content[0]`; auto-retry without `temperature` on that specific
    `ValidationException`), not hardcoded to Ergo by name. Requires
    `boto3>=1.45.5` for the SDK to parse reasoning-content blocks at all
    (upgraded from 1.35.49 - older versions report them as
    `SDK_UNKNOWN_MEMBER`).
    - **Per-model token ceilings** (`_MODEL_LIMITS` in
      `_call_openai_with_retry`): Ergo is configured for 128,000 output
      tokens and a 500,000-token input ceiling (pre-flight-checked with a
      cheap ~4-chars/token estimate - Bedrock itself still enforces the
      real limit). An earlier hardcoded global `min(max_tokens, 16384)`
      (tuned for Sonnet) was silently starving Ergo - confirmed on a real
      end-to-end run against a genuinely messy scanned lease (Sheehy,
      Argon property test set): only 22/55 fields got a real
      interpretation, the rest fell back to raw, badly-OCR'd text
      appearing verbatim in the final Word doc's Summary column (e.g.
      `"The tem1 "Additif!llal Rt:I!!" shall include..."`). After raising
      Ergo's ceiling and re-running the identical job: **48/48 fields
      interpreted correctly** on the first pass, with clean, accurate,
      well-structured restatements of the same badly-garbled clauses
      (verified by reading the actual generated .docx, not just logs).

Everything else at the repo root that *isn't* `lease_summary_app/` is either
reference material (`docs/`, `fixtures/`) or retired prior products kept on
disk but not tracked in git (`archive/` — ai_attorney, the old 4-phase
"redact-system" pipeline, a C# provisions API, a SharePoint reporting
portal, etc.). See `git log` on this repo for how/why those got split out.

## Active work: Legal Companion (SJ ↔ LC handoff)

SeedJura ("SJ") is building a UI where a user can summarize one tenant's
lease, or a whole property's leases grouped by tenant, by clicking a button
that launches into **this app** ("LC" = Legal Companion). That integration
lives in `lease_summary_app/legal_companion.py` + `graph_client.py`.

**The authoritative spec is NOT in this repo** — it's
`C:\seedJura\SJ_Handoff_Documentation\SJ_BUILD_GUIDE.md` (v3) on the dev
machine. Read that before touching this integration; an earlier v2 draft
(archived under `archive/other_branch_scaffolding/redact-platform/docs/`)
described a different, abandoned design (an internal folder API SJ would
build) — don't build against that one.

### Current state (verified live against a real SJ SharePoint tenant)

- `legal_companion.py` verifies a signed JWT SJ redirects the user's browser
  to (`GET /legal-companion/launch?token=...`), then resolves the real
  document location via Microsoft Graph and hands off to the existing
  pipeline (`_run_multi_file_pipeline` in `app.py` — the same code path a
  browser folder-upload uses).
- **Property-level only** (per product decision — the single-named-tenant
  launch shape SJ's v3 doc documents, via `tenant_names`/`suite_name`
  fuzzy-matched against folder names, is retired): every launch carries
  `property_id` + `folder_id` and means "summarize every tenant in this
  property." If `folder_id`'s top level has a child folder literally named
  `Tenants/`, LC fans out one independent background job per tenant
  subfolder under it. This convention is still unconfirmed beyond one real
  sample property — if a property's root has no such folder, the launch
  now fails loudly with the real top-level folder names (an earlier
  version silently treated the whole property as one tenant's document
  set in that case — removed, since it would have fed every tenant's
  lease to the AI as if it were one document).
- The browser itself is no longer dead-ended on a static confirmation
  page: `/legal-companion/launch` redirects it into
  `lease_summary_app/static/legal_companion.html`, which polls
  `GET /legal-companion/ui-status/{job_id}` to show live progress, the
  human-verification (HITL) form for flagged fields, a per-tenant overview
  table for the property-level fan-out, and — once complete — download
  buttons plus a "Return to SeedJura" link (`return_url` from the JWT).
- SJ polls `GET /api/v1/jobs/{job_id}/deliverables` (and
  `.../deliverables/{kind}`) for `docx`/`xml`/`json` — this now actually
  works; the JSON file previously was never saved into the job's own
  directory (only to the user's local output folder), fixed in `app.py`.
  This is still pull/polling, not a push callback to SJ.

### Secrets (none of these are in this repo, and shouldn't be)

All in `C:\seedJura\` on the dev machine, following the pattern in
`legal_companion.py`/`graph_client.py` (env var first, then one of these
files):

| File | What it is |
|---|---|
| `sj_lc_jwt_secret.txt` | HS256 secret SJ signs the launch JWT with |
| `lc_deliverables_api_key.txt` | Key SJ sends as `x-service-key` when polling |
| `lc_graph_tenant_id.txt` / `lc_graph_client_id.txt` / `lc_graph_client_secret.txt` | Azure AD app registration ("SeedJura Legal Intelligence") with `Files.ReadWrite.All` on SJ's tenant — this is what actually talks to SharePoint |

If any of these are missing, the app logs/generates the JWT ones itself on
first run; the Graph ones **cannot** be auto-generated (Azure-issued) — if
missing, `graph_client.py` raises a clear error telling you where to put
them.

### Known gaps (also flagged in `legal_companion.py`'s module docstring)

1. ~~No concurrency cap~~ — **done**: property-level fan-out now submits
   into a shared, process-wide `ThreadPoolExecutor` (`legal_companion._tenant_pool`,
   size via `LC_PROPERTY_FANOUT_CONCURRENCY` env var, default 5) instead of
   firing one raw thread per tenant. Tenants beyond the cap sit as
   `"queued"` until a slot frees up. `legal_companion.html`'s property
   overview surfaces this honestly - in-progress/queued counts, and a
   rough "X minutes remaining" estimate once at least one tenant has
   finished (no estimate is shown before that, rather than guessing).
   Verified in this session with a mocked pipeline and a cap-exceeding
   tenant count: the cap was never exceeded, queued tenants drained
   through it correctly, and the ETA field populated/cleared as expected.
1b. **General OCR-garbling detection, second-chance re-OCR, and HITL for
   it** (added 2026-12-21, `lease_summary_tool.py` + `app.py`) — found via
   the same real Sheehy/Argon test: a 2003-era scanned lease's PDF had a
   pervasively mediocre embedded text layer (baked in by whatever legacy
   OCR tool first digitized it decades ago) across nearly every page, not
   just the handwritten-date pattern the pipeline already handled.
   `_rate_text_quality()` scores a page's text for OCR-garbling
   signatures (punctuation fused mid-word, digits fused into words);
   below `QUALITY_THRESHOLD` (0.98), `_extract_pdf` gives the page a
   second chance via fresh Tesseract OCR at 300 DPI and keeps whichever
   version scores better - confirmed live: this alone fixed 14 of 16
   flagged pages on the real document (verified the underlying scan was
   actually clean; the garbling was 100% a bad legacy OCR pass, not image
   quality). Any page still below threshold after that gets wrapped in
   paired `[LOW-OCR-CONFIDENCE-PAGE-START/END]` markers - the same
   inline-marker convention `[handwritten...]` already used - so
   `app.py`'s existing span-overlap HITL detection (now generalized, one
   shared function) routes any field sourced from that page to human
   review via a screenshot, even when the AI's extraction/interpretation
   of the garbled text looks confident. Verified with a controlled test
   (re-OCR forced to fail, simulating a page too poor to rescue): the
   flagged span correctly contained the known-garbled clause's position,
   and `app.py` correctly flagged it for HITL despite a "confident-
   looking" field value.
   ~~Still open: Microsoft Graph throttling (429) has no retry/backoff~~ —
   **done**: every Graph (and token-endpoint) call in `graph_client.py`
   now goes through `_request_with_retry`, which retries `429`/`5xx`/
   transport errors with exponential backoff + jitter, honoring Graph's
   own `Retry-After` header when present, up to 5 attempts before giving
   up and surfacing the same error as before. Verified with a scripted
   fake transport (no real network calls): retries through repeated
   `429`s respecting `Retry-After`, through transient `503`s, gives up
   and returns the last failing response after exhausting retries, never
   retries a non-retryable status like `404`, and retries a dropped
   connection too.
2. ~~No embedded review UI~~ — **done**: `legal_companion.html` + `GET
   /legal-companion/ui-status/{job_id}` now give an SJ-launched browser a
   real progress / HITL / property-overview / download / "Return to
   SeedJura" flow (see `app.py`'s existing `/api/verify*`/`/api/report`/
   `/api/download*` endpoints, which this reuses directly). Verified so far
   only against synthetic job metadata and a fully-mocked Graph client in
   this session — **not yet run against a real JWT + real browser + real
   SharePoint folder.**
3. **Deployment target:** LC is currently running on a test EC2 instance,
   not co-located on SJ's server the way v3 assumes (reverse proxy to
   `127.0.0.1:8092`). The plan is to finish/harden on EC2 first, then do a
   one-time install onto SJ's server — treat that move as a deployment
   step, not an ongoing dev environment.
4. One AI "interpretation" call failed once during live testing with a
   generic error unrelated to this integration (pre-existing `engine.py`
   code) — not yet confirmed whether it's transient or a real bug.
5. **The single-named-tenant launch shape is retired.** Per product
   decision, every launch is now property-level only (`property_id` +
   `folder_id`, fans out per tenant subfolder under a literal `Tenants/`
   folder). `graph_client.find_tenant_folder` (fuzzy-matching a folder name
   against `tenant_names`/`suite_name`) is unused code kept around, not a
   gap — there's no folder-ambiguity HITL screen because there's no
   folder-matching step left to be ambiguous about. What's still a real gap:
   a property whose root has no literal `Tenants/` folder just fails the
   whole launch loudly (good — no more silent mis-grouping) but with no
   human-review path to fix it from inside LC's own UI.

### Plan — what's left before this ships

**Phase 1 — Harden LC on EC2 (current phase)**
- [x] Add a bounded worker pool/concurrency cap for the property-level
      fan-out — `legal_companion._tenant_pool`, default 5, tunable via
      `LC_PROPERTY_FANOUT_CONCURRENCY`. Surfaced to the user honestly in
      `legal_companion.html` (queued/in-progress counts, rough ETA once
      data exists) rather than hiding the wait.
- [x] Add retry/backoff for Microsoft Graph `429`/`5xx` throttling in
      `graph_client.py` — `_request_with_retry`, honors `Retry-After`,
      exponential backoff + jitter, 5 attempts.
- [ ] Confirm whether the Call 2 interpretation failure seen in testing was
      transient or a real bug; add retry/backoff if it recurs.
- [x] **Build the embedded HITL review UI** for flagged-field confirmation
      and the property-level progress/overview screen — `legal_companion.html`
      + `/legal-companion/ui-status/{job_id}`, reusing the pipeline's
      existing `/api/verify*`/`/api/report`/`/api/download*` endpoints.
      Includes the "Return to SeedJura" link (`return_url` from the JWT,
      carried down into property-level child jobs too).
  - [ ] **Not yet done:** run one real end-to-end pass of this new UI — a
        real JWT, a real browser, against a real (or sandboxed) SharePoint
        folder — to confirm it actually works beyond this session's
        synthetic-metadata and mocked-Graph-client checks.
  - [ ] **Not yet done:** a human-review path for a property whose root has
        no `Tenants/` folder (today: a loud failure, no in-UI way to fix it).
- [ ] Confirm the "literal `Tenants/` folder" convention with SJ — it's
      inferred from one real property, not confirmed to generalize to
      every property's folder structure. This is now the *only* way LC
      finds tenants (the single-tenant fuzzy-match path is retired), so
      getting this wrong on a differently-structured property is a harder
      failure than before (a loud one, at least, not silent).
- [ ] Resolve the `agreement_type` gap SJ's own v3 doc flags as open (§8):
      how does LC know if a folder is PSA vs. lease when a property-level
      launch doesn't carry `agreement_type` per tenant.

**Phase 2 — Package for a real install**
- [x] Decide the deployment artifact for SJ's server: a **plain Python
      service**, not the PyInstaller exe (`build_exe.py` stays maintained
      separately for desktop/individual distribution only) and not a
      container (no confirmed Windows-container support on SJ's side).
      Reasoning: matches how the app has actually been run/tested all
      session, and is the fastest path to patch issues after install.
- [x] SJ's actual install paths on their server (given directly by SJ, not
      guessed):
      - Python: `C:\python315`
      - Tesseract OCR: `C:\OCR`
      - App install root: `C:\Applications\legalcompanion`
- [x] None of the above get reinstalled by `BUILD.bat`/the desktop
      installer - that installer is for the separate desktop EXE path.
      For SJ's server, the app needs to be told where these already-
      installed things live:
      - Tesseract: `lease_summary_tool._find_tesseract()` previously only
        checked `PATH` + a fixed list of common Windows install paths -
        `C:\OCR` wasn't one of them. Added a `TESSERACT_CMD` environment
        variable override (checked first, before PATH/guessing) - set it
        to `C:\OCR` if `tesseract.exe` sits directly in that folder, or to
        the exact `tesseract.exe` path if it's nested one level deeper
        (**unconfirmed - verify which on SJ's server before relying on
        it**).
      - Python: no code change needed - it's the interpreter that *runs*
        this app, not something the app looks up at runtime. Install/run
        using `C:\python315\python.exe` explicitly in whatever service
        wrapper/script launches it (e.g.
        `C:\python315\python.exe -m pip install -r requirements.txt`,
        then `C:\python315\python.exe -m uvicorn app:app --host 127.0.0.1
        --port 8092` from inside the deployed `lease_summary_app/`).
      - App install root: deploy the repo (at minimum `lease_summary_app/`
        plus the root-level `lease_summary_tool.py`, `redactor.py`,
        `redaction_whitelist.txt`, `field_anchors.json` it imports) under
        `C:\Applications\legalcompanion`. `graph_client.py`/
        `legal_companion.py`'s secrets-file fallback already resolves
        relative to wherever those two files physically land, so this
        needs no extra config - it's in addition to (not instead of) the
        `C:\seedJura` secrets/logs/templates location the app already
        uses, which doesn't need to move.
- [ ] Required env vars for the service process (Graph credentials and AWS
      credentials already exist - see below - the one unresolved item is
      confirming `TESSERACT_CMD`'s exact value):
      `TESSERACT_CMD`, `LC_GRAPH_TENANT_ID`, `LC_GRAPH_CLIENT_ID`,
      `LC_GRAPH_CLIENT_SECRET`, `SJ_LC_JWT_SECRET`,
      `LC_DELIVERABLES_API_KEY`, plus AWS credentials for Bedrock (env
      vars, `~/.aws/credentials`, or an IAM role - boto3's standard chain,
      already resolvable in this environment).
- [ ] Write the actual install runbook: secrets handoff, the reverse-proxy
      rule SJ needs to add, port, how to push an update later.

**Phase 3 — Move onto SJ's server**
- [ ] SJ adds their reverse-proxy rule (`/legal-companion/* -> LC`).
- [ ] Hand off `SJ_LC_JWT_SECRET` and `LC_DELIVERABLES_API_KEY` out-of-band.
- [ ] Install LC on SJ's server; confirm the Graph credential (already
      scoped to SJ's own tenant, so this should be a non-issue) still
      resolves correctly from the new location.
- [ ] Treat this move itself as a release, not an ongoing dev loop — see
      "Deployment target" above for why.

**Phase 4 — Real end-to-end test with SJ's UI**
- [ ] SJ builds their side — the launch button, JWT minting, and the
      deliverables-polling loop — against the documented contract.
- [ ] Run one real tenant-level launch fully end to end: real button click
      → real browser redirect → real JWT → LC processes → SJ polls → SJ
      downloads the files.
- [ ] Run one real property-level launch end to end.
- [ ] Confirm SJ's UI correctly surfaces `metadata.confidence_flags` /
      `unresolved_handwriting` if they intend to show that to their users.

**Phase 5 — Production readiness**
- [ ] Rotation policy for all three secret pairs.
- [ ] Define how long LC retains a completed job's files before cleanup
      (flagged as unresolved in SJ's own v3 doc, §8 — nothing currently
      cleans up `WORK_DIR`).
- [ ] Decide on monitoring/alerting for job failures (today, nothing beyond
      the per-job `meta.json` error field — no aggregate visibility).

### How to test this without SJ's real UI

Mint a signed test JWT yourself and hit the running app directly — this is
how the integration was verified above, entirely independent of SJ's actual
button/backend:

```python
import jwt, time, uuid
secret = open(r"C:\seedJura\sj_lc_jwt_secret.txt").read().strip()
now = int(time.time())
payload = {
    "sub": "someone@seedjura.com",
    "folder_id": "<a real SharePoint folder sharing URL for a PROPERTY root>",
    "property_id": "29",  # required - every launch is property-level now
    "return_url": "/PRM/PropertyDetails/29",
    "jti": str(uuid.uuid4()), "iat": now, "exp": now + 60,
    "iss": "seedjura", "aud": "legal-companion",
}
print(jwt.encode(payload, secret, algorithm="HS256"))
```

Then open `GET /legal-companion/launch?token=<that>` **in a browser** (it
redirects into `legal_companion.html`, which needs to run in a real browser
to poll/render) and separately poll
`GET /api/v1/jobs/{job_id}/deliverables` with
`x-service-key: <lc_deliverables_api_key.txt>` to exercise SJ's side of
the contract.

## Repo layout (post-reorg)

- `lease_summary_app/` — the live product.
- `lease_summary_tool.py`, `redactor.py`, `redaction_whitelist.txt` — root-level
  because `lease_summary_app` actually imports/loads them from the parent
  dir at runtime. Don't move them without updating `build_exe.py`'s
  PyInstaller `datas` list too.
- `docs/` — project docs and session notes, tracked.
- `fixtures/` — sample contracts/NDAs/redline outputs used for testing, tracked.
- `archive/` — retired products and one-off backups, kept on disk,
  **gitignored** (not tracked going forward — see `.gitignore`).
- `TestInput/`, `TestOutput/`, `Stage/`, `Completed/`, `tmp/`, `backups/` —
  local scratch directories, gitignored.

## Branch

This work is on `lease-summary-multi-file` (pushed to
`github.com:cdonathan/legal.git`). Other branches (`master`,
`ai-attorney-v3-cascade`, `redact-system`, `main`) are earlier, unrelated
product generations in the same repo's history.
