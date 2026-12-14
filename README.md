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
- AI backend: migrated from OpenAI to **AWS Bedrock** (Claude Sonnet 4.5,
  `us-east-1`) — `engine.py`'s function/variable names still say "openai" in
  places; that's a naming leftover, not a dual-backend setup.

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
- Two launch shapes, told apart by folder structure, not by claim shape:
  - **Tenant-level** (`tenant_names` + `suite_name` present — the shape SJ's
    v3 doc actually documents): recursively fuzzy-matches those signals
    against folder names (`graph_client.find_tenant_folder`) to find the
    tenant's own folder.
  - **Property-level** (`property_id` only — *not* in SJ's v3 doc; inferred
    from one real sample token SJ sent): if a literal `Tenants/` folder
    exists, fans out one independent background job per tenant subfolder.
    Confirm this generalizes with SJ before relying on it.
- SJ polls `GET /api/v1/jobs/{job_id}/deliverables` (and
  `.../deliverables/{kind}`) for `docx`/`xml`/`json` — this now actually
  works; the JSON file previously was never saved into the job's own
  directory (only to the user's local output folder), fixed in `app.py`.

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

1. **No concurrency cap** on the property-level fan-out — a 137-tenant test
   property spawned 137 threads at once. Needs a bounded worker pool before
   this goes near production.
2. **No embedded review UI.** SJ's spec assumes LC has its own self-contained
   screen for human review (handwritten-date confirmation, and now
   ambiguous folder matches too). Today, a handwriting pause just reports
   "processing" until the pipeline's own timeout elapses; an ambiguous
   folder match is a hard failure with the candidate list in the error.
   This is a real build item in Phase 1 below, not a documentation gap.
3. **Deployment target:** LC is currently running on a test EC2 instance,
   not co-located on SJ's server the way v3 assumes (reverse proxy to
   `127.0.0.1:8092`). The plan is to finish/harden on EC2 first, then do a
   one-time install onto SJ's server — treat that move as a deployment
   step, not an ongoing dev environment.
4. One AI "interpretation" call failed once during live testing with a
   generic error unrelated to this integration (pre-existing `engine.py`
   code) — not yet confirmed whether it's transient or a real bug.

### Plan — what's left before this ships

**Phase 1 — Harden LC on EC2 (current phase)**
- [ ] Add a bounded worker pool/concurrency cap for the property-level
      fan-out (currently unbounded — a 137-tenant property fired off 137
      threads at once in testing).
- [ ] Confirm whether the Call 2 interpretation failure seen in testing was
      transient or a real bug; add retry/backoff if it recurs.
- [ ] **Build the embedded HITL review UI.** This is a real, committed task,
      not optional — SJ's spec assumes LC is fully self-contained for human
      review (§4: "none of this reaches your systems"), and right now
      there is no page a reviewer can actually use:
  - [ ] A review screen inside LC's webapp (served from `legal_companion.py`,
        not the existing `static/index.html` wizard, which assumes a local
        user driving the whole upload-to-download flow) that a human opens
        for a given `job_id` to see what's flagged.
  - [ ] Wire it to the pipeline's *existing* verification machinery —
        `GET /api/status/{job_id}`, `GET /api/verify-screenshot/{job_id}/{field}`,
        `POST /api/verify/{job_id}` already do the real work for handwriting
        confirmation; today only the local wizard UI calls them, SJ-originated
        jobs have no page that does.
  - [ ] Add the second kind of review item SJ's v3 doc also calls for (§3.2
        step 4) that doesn't exist in the pipeline at all yet: an ambiguous
        or failed tenant-folder match. Today that's a hard failure in
        `legal_companion.py` (see `_run_legal_companion_resolution`) — it
        needs to instead pause and show the candidate folder list for a
        human to pick from, the same way a flagged field pauses for
        confirmation.
  - [ ] Match the one-continuously-updating-page UX SJ's doc describes:
        launch → waiting screen → (review screen, if anything's flagged) →
        finished-summary screen with the "Return to SeedJura" link back to
        `return_url`. Right now `/legal-companion/launch` only ever returns
        a static "processing started" confirmation page — there's nothing
        after it.
- [ ] Confirm the "literal `Tenants/` folder" convention with SJ — it's
      inferred from one real property, not confirmed to generalize to
      every property's folder structure.
- [ ] Resolve the `agreement_type` gap SJ's own v3 doc flags as open (§8):
      how does LC know if a folder is PSA vs. lease when a property-level
      launch doesn't carry `agreement_type` per tenant.

**Phase 2 — Package for a real install**
- [ ] Decide the deployment artifact for SJ's server: the existing
      PyInstaller exe path (`build_exe.py`), a plain Python service, or
      containerized.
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
    "folder_id": "<a real SharePoint folder sharing URL>",
    "tenant_names": ["Aldo"], "suite_name": "E0010",  # tenant-level
    # or: "property_id": "29",                         # property-level
    "return_url": "/PRM/PropertyDetails/29",
    "jti": str(uuid.uuid4()), "iat": now, "exp": now + 60,
    "iss": "seedjura", "aud": "legal-companion",
}
print(jwt.encode(payload, secret, algorithm="HS256"))
```

Then `GET /legal-companion/launch?token=<that>` and poll
`GET /api/v1/jobs/{job_id}/deliverables` with
`x-service-key: <lc_deliverables_api_key.txt>`.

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
