"""
Legal Companion (LC) integration - SJ <-> LC handoff
=====================================================
Implements the SJ-facing side described in
C:\\seedJura\\SJ_Handoff_Documentation\\SJ_BUILD_GUIDE.md (v3 - the
authoritative, current spec; the older v2 doc some earlier comments in
this codebase referenced lived only in the archived redact-platform
mono-repo and assumed a since-abandoned internal-folder-API design): a
launch endpoint that verifies a short-lived JWT minted by SeedJura (SJ),
resolves the real document location via Microsoft Graph, runs the
existing pipeline, and exposes a small deliverables-polling API SJ calls
afterward.

STATUS: the OneDrive/SharePoint pull (v3 §3) is now implemented via
graph_client.py, using an Azure AD app registration ("SeedJura Legal
Intelligence") that SJ's tenant admin has already granted
Files.ReadWrite.All - confirmed working against a real SJ SharePoint
folder, not just the design doc. This replaces the earlier
"awaiting_onedrive_integration" stub.

Two launch shapes:

  - Tenant-level ("summarize this lease" - the shape v3 §2.1 actually
    documents): the JWT carries `tenant_names` (array) and/or
    `suite_name`. Per v3 §3.2's documented algorithm, recursively
    fuzzy-match folder names under `folder_id` against those signals
    (attorney-created folder naming varies and isn't guaranteed to
    cleanly contain either signal - see graph_client.find_tenant_folder)
    to find the tenant's own folder, then run the pipeline on everything
    under it, as a single job keyed by this launch's own jti.
  - Property-level ("summarize grouped by tenant" - NOT in v3 at all;
    this is new ground inferred from one real sample launch token
    (carrying `property_id`, no tenant_names/suite_name) plus the real
    folder structure it resolved to, not a confirmed SJ contract): if
    `folder_id`'s top level has a child folder literally named "Tenants"
    containing subfolders, fan out one independent job per subfolder, so
    one slow/stuck tenant can't block the rest of the property. The
    parent job_id (== jti) tracks the set of per-tenant child job_ids;
    SJ polls the parent and gets back one set of deliverables per
    tenant. Confirm this generalizes before relying on it broadly - it's
    based on what one real property's folder happened to look like.

Known gap (not addressed by this module): v3 §3.2 step 4 says an
ambiguous/failed folder match becomes a human-review item "fully
self-contained inside LC's embedded UI" - that UI doesn't exist yet, nor
does one for the pipeline's own pre-existing handwriting-verification
pause. Both cases currently fail the job outright (folder-match
ambiguity) or silently proceed with fields flagged "NEEDS VERIFICATION"
once a timeout elapses (handwriting), rather than truly pausing for a
human the way v3 describes.

job_id == jti
-------------
SJ's backend mints the launch JWT (including a random `jti`) and
redirects the user's BROWSER to this module's /legal-companion/launch
endpoint - a page navigation, not a server-to-server call SJ's backend
gets a response from. That means SJ's backend has no channel to learn a
freshly-minted job id from LC afterward. Resolution (confirmed over chat,
not SJ_BUILD_GUIDE.md itself - that doc has a gap here): LC uses the
incoming token's own `jti` AS the job_id. SJ's backend already has the
`jti` (it generated it), so it can poll
GET /api/v1/jobs/{job_id}/deliverables with that same value with no new
mechanism needed on SJ's side. For a property-level launch, that same
jti/job_id becomes the PARENT job id; the per-tenant child jobs get their
own freshly-generated ids, recorded against the parent.
"""

import os
import re
import json
import time
import uuid
import secrets
import threading
from typing import Optional

import jwt as pyjwt
from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse

import graph_client


# =============================================================================
# SECRETS
# =============================================================================
# Two secrets cross the SJ/LC boundary that THIS module owns (the Graph
# credential graph_client.py uses is a separate, third credential - see
# that module's docstring - since it's issued by Azure AD/SJ's tenant
# admin, not minted by either side here):
#   - SJ_LC_JWT_SECRET: SJ signs the launch JWT with this, LC verifies.
#   - LC_DELIVERABLES_API_KEY: LC issues this to SJ, SJ sends it as
#     x-service-key when polling for deliverables.
#
# Neither secret is something a USER supplies (unlike the OpenAI API key) -
# these are generated once, by whichever side provisions them. If not
# found via env var or the persisted file below, a fresh one is generated
# and persisted automatically so it survives app restarts - and printed
# once, loudly, so it can be copied out and handed to the other side
# out-of-band (never committed to source control or left in a doc/chat).
_SECRETS_DIR_CANDIDATES = [
    r"C:\seedJura",
    os.path.dirname(os.path.abspath(__file__)),
    os.path.expanduser("~"),
]


def _secrets_dir() -> str:
    for d in _SECRETS_DIR_CANDIDATES:
        if os.path.isdir(d):
            return d
    return _SECRETS_DIR_CANDIDATES[-1]


def _load_or_create_secret(env_var: str, filename: str, label: str) -> str:
    """
    Resolve a secret in this order: environment variable -> persisted file
    (searched across _SECRETS_DIR_CANDIDATES) -> generate a new one and
    persist it to the first writable candidate directory. Never silently
    regenerates once a value exists anywhere, so restarting the app can't
    accidentally invalidate a secret the other side already has.
    """
    env_val = os.environ.get(env_var)
    if env_val:
        return env_val.strip()

    for d in _SECRETS_DIR_CANDIDATES:
        p = os.path.join(d, filename)
        if os.path.exists(p):
            with open(p, "r") as f:
                val = f.read().strip()
            if val:
                return val

    new_val = secrets.token_hex(32)  # 64 hex chars, 256 bits
    target_dir = _secrets_dir()
    try:
        os.makedirs(target_dir, exist_ok=True)
        target_path = os.path.join(target_dir, filename)
        with open(target_path, "w") as f:
            f.write(new_val)
        location_msg = f"saved to {target_path}"
    except OSError:
        location_msg = "NOT saved to disk (no writable location found) - set it via the environment variable instead on next run"

    print("=" * 70)
    print(f"  [Legal Companion] Generated a new {label}.")
    print(f"  {location_msg}")
    print(f"  Value (copy this to the other side out-of-band, then delete")
    print(f"  from chat/terminal history - do not commit it anywhere):")
    print(f"    {env_var}={new_val}")
    print("=" * 70)
    return new_val


SJ_LC_JWT_SECRET = _load_or_create_secret(
    "SJ_LC_JWT_SECRET", "sj_lc_jwt_secret.txt", "launch-token signing secret (SJ_LC_JWT_SECRET)"
)
LC_DELIVERABLES_API_KEY = _load_or_create_secret(
    "LC_DELIVERABLES_API_KEY", "lc_deliverables_api_key.txt", "deliverables API key (LC_DELIVERABLES_API_KEY)"
)


# =============================================================================
# REPLAY PROTECTION - single-use jti tracking
# =============================================================================
# The launch token is single-use per SJ_BUILD_GUIDE.md §2.1: "LC tracks
# every jti it's already consumed and rejects a repeat, so a captured
# launch URL can't be replayed even within the 60-second window." Simple
# in-memory set is sufficient - tokens expire in 60s, so nothing needs to
# be remembered past a few minutes; a periodic purge keeps this from
# growing unbounded over a long-running process.
_CONSUMED_JTI_LOCK = threading.Lock()
_consumed_jti: dict = {}  # jti -> consumed_at (unix timestamp)
_JTI_MEMORY_WINDOW_SEC = 10 * 60  # purge entries older than this


def _check_and_consume_jti(jti: str) -> bool:
    """Returns True if jti was not seen before (and records it now), False if it's a replay."""
    now = time.time()
    with _CONSUMED_JTI_LOCK:
        # Purge old entries opportunistically.
        stale = [j for j, t in _consumed_jti.items() if now - t > _JTI_MEMORY_WINDOW_SEC]
        for j in stale:
            del _consumed_jti[j]

        if jti in _consumed_jti:
            return False
        _consumed_jti[jti] = now
        return True


# =============================================================================
# ROUTER
# =============================================================================
router = APIRouter()

_JOB_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,128}$')  # jti/job_id - no path-traversal chars


def _safe_job_id(job_id: str) -> str:
    if not _JOB_ID_RE.match(job_id or ""):
        raise HTTPException(400, "Invalid job_id")
    return job_id


def _slugify_tenant_label(name: str, fallback: str) -> str:
    """Turn a Graph folder name into a safe-ish label for job purpose text
    and directory bits - the raw name (e.g. 'Aldo_E0010') is already kept
    verbatim as the lookup key in tenant_jobs; this is only used for
    display strings that end up in filenames/logs."""
    name = (name or "").strip()
    if not name:
        return fallback
    return re.sub(r'[\\/:*?"<>|]+', "_", name)[:120]


# =============================================================================
# DOCUMENT PULL - download Graph-listed files into a job's sources/ dir
# =============================================================================

def _download_to_sources(job_dir: str, doc_items: list) -> list:
    """
    Download every Graph file-item dict in doc_items (as returned by
    graph_client.collect_documents()) into job_dir/sources/, using the
    same filename-collision handling as /api/upload-files, so a
    Graph-sourced job's sources/ directory is indistinguishable from a
    browser-upload job's. Returns the list of local file paths, sorted
    (matching scan_folder()'s own sort), skipping any individual file
    that fails to download rather than failing the whole job.
    """
    sources_dir = os.path.join(job_dir, "sources")
    os.makedirs(sources_dir, exist_ok=True)

    saved_paths = []
    skipped = []
    for item in doc_items:
        try:
            drive_id = item["parentReference"]["driveId"]
            content = graph_client.download_item_content(drive_id, item["id"])
        except Exception as e:
            skipped.append({"name": item.get("name"), "reason": str(e)[:200]})
            continue

        base_name = os.path.basename((item.get("name") or "document").replace("\\", "/"))
        base_name = re.sub(r'[\\/]+', '_', base_name).strip() or "document"
        dest_path = os.path.join(sources_dir, base_name)
        if os.path.exists(dest_path):
            stem, ext = os.path.splitext(base_name)
            dest_path = os.path.join(sources_dir, f"{stem}_{uuid.uuid4().hex[:6]}{ext}")
        with open(dest_path, "wb") as f:
            f.write(content)
        saved_paths.append(dest_path)

    if skipped:
        try:
            with open(os.path.join(job_dir, "graph_download_skipped.json"), "w") as f:
                json.dump(skipped, f, indent=2)
        except OSError:
            pass

    return sorted(saved_paths)


def _collect_download_and_run(job_id: str, job_dir: str, drive_id: str, item_id: str,
                               preparer: str, purpose: str, agreement_type: str):
    """
    Thread target for a SINGLE tenant's worth of work: recursively collect
    its documents from Graph, download them, then run the pipeline.
    Used directly (not via an extra thread) for a tenant-level launch,
    which is already running inside its own background thread from
    legal_companion_launch(); used AS a thread's target for each tenant in
    a property-level fan-out, so one tenant's slow Graph listing/download
    can't delay starting every other tenant's (the bug this replaced: the
    first version of this module did every tenant's collect+download
    synchronously, one after another, inside the single orchestrator
    thread - for a property with 100+ tenant subfolders, that meant the
    parent job reported zero progress for however long that whole serial
    pass took).
    """
    from app import _save_meta, _load_meta, WORK_DIR  # noqa: PLC0415

    def _fail(message: str):
        meta = _load_meta(job_dir) or {}
        meta["status"] = "error"
        meta["error"] = message
        meta["error_kind"] = "legal_companion_graph"
        _save_meta(job_dir, meta)

    try:
        docs = graph_client.collect_documents(drive_id, item_id)
    except Exception as e:
        _fail(f"Could not enumerate documents: {e}")
        return
    if not docs:
        _fail("No supported documents (PDF/DOCX/DOC/TXT) found")
        return

    local_files = _download_to_sources(job_dir, docs)
    if not local_files:
        _fail("All documents failed to download - see graph_download_skipped.json")
        return

    # Already inside a background thread - call the pipeline directly
    # rather than spawning yet another one.
    from app import _run_multi_file_pipeline  # noqa: PLC0415
    sources_dir = os.path.join(job_dir, "sources")
    _run_multi_file_pipeline(job_id, job_dir, sources_dir, sources_dir, local_files, preparer, purpose, agreement_type)


# =============================================================================
# LAUNCH - JWT verification, folder resolution, job fan-out
# =============================================================================

@router.get("/legal-companion/launch", response_class=HTMLResponse)
def legal_companion_launch(token: str = Query(...)):
    """
    SJ_BUILD_GUIDE.md §2.2 - verifies the launch JWT SJ's backend minted
    and redirected the user's browser to, then creates a job keyed by the
    token's own `jti` (see module docstring for why) and kicks off real
    document processing in the background.
    """
    try:
        claims = pyjwt.decode(
            token,
            SJ_LC_JWT_SECRET,
            algorithms=["HS256"],
            issuer="seedjura",
            audience="legal-companion",
            options={"require": ["exp"]},
        )
    except pyjwt.ExpiredSignatureError:
        raise HTTPException(401, "Launch token has expired")
    except pyjwt.InvalidIssuerError:
        raise HTTPException(401, "Launch token has the wrong issuer")
    except pyjwt.InvalidAudienceError:
        raise HTTPException(401, "Launch token has the wrong audience")
    except pyjwt.InvalidTokenError as e:
        raise HTTPException(401, f"Invalid launch token: {e}")

    # Required claims per SJ_BUILD_GUIDE.md v3 §2.1: sub/folder_id/jti/exp.
    # v3 itself says tenant_names/suite_name/return_url are "required for
    # this flow to work correctly" but explicitly notes LC's verifier does
    # NOT hard-reject a token missing them - this module follows that. A
    # real property-level launch token (carrying property_id, no
    # tenant_names/suite_name at all) confirmed that's the right call:
    # which of {tenant-level, property-level} a launch is gets decided
    # below from the REAL FOLDER STRUCTURE once resolved, not from which
    # optional claims happen to be set.
    required = ["sub", "folder_id", "jti"]
    missing = [c for c in required if not claims.get(c)]
    if missing:
        raise HTTPException(400, f"Launch token missing required claim(s): {', '.join(missing)}")

    jti = claims["jti"]
    if not _JOB_ID_RE.match(jti):
        raise HTTPException(400, "Launch token's jti is not a valid job identifier")

    if not _check_and_consume_jti(jti):
        raise HTTPException(401, "This launch token has already been used (jti replay)")

    # job_id == jti - see module docstring. Imported lazily to avoid a
    # circular import (app.py imports this module).
    from app import WORK_DIR, _save_meta, _load_meta  # noqa: PLC0415

    job_id = jti
    job_dir = os.path.join(WORK_DIR, job_id)
    if os.path.exists(job_dir):
        # jti is meant to be single-use; a pre-existing job directory
        # means this was already launched once (the in-memory replay
        # check above covers the common case, but a job directory
        # surviving a process restart would bypass that - this catches
        # it too).
        raise HTTPException(401, "This launch token has already been used (job already exists)")
    os.makedirs(job_dir, exist_ok=True)

    sj_claims = {
        "sub": claims["sub"],
        "folder_id": claims["folder_id"],
        "return_url": claims.get("return_url"),
        "property_id": claims.get("property_id"),
        "tenant_names": claims.get("tenant_names"),
        "suite_name": claims.get("suite_name"),
        "agreement_type": claims.get("agreement_type", "lease"),
    }

    job_meta = {
        "job_id": job_id,
        "mode": "legal_companion",  # becomes legal_companion_tenant or
                                     # legal_companion_property once the
                                     # background resolution below figures
                                     # out which this launch actually is
        "status": "processing",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "phases": {"launch": "done (token verified)", "resolve_folder": "pending"},
        "sj_claims": sj_claims,
        "doc_filepaths": {},
    }
    _save_meta(job_dir, job_meta)

    thread = threading.Thread(
        target=_run_legal_companion_resolution,
        args=(job_id, job_dir, sj_claims),
        daemon=True,
    )
    thread.start()

    tenant_label = ", ".join(sj_claims.get("tenant_names") or []) or None
    label = (
        (tenant_label and sj_claims.get("suite_name") and f"{tenant_label} ({sj_claims['suite_name']})")
        or tenant_label
        or sj_claims.get("suite_name")
        or (sj_claims.get("property_id") and f"property {sj_claims['property_id']}")
        or sj_claims["folder_id"]
    )
    html = f"""
    <html><head><title>Legal Companion - Processing started</title>
    <style>body{{font-family:sans-serif;max-width:640px;margin:60px auto;color:#0F172A}}
    code{{background:#F1F5F9;padding:2px 6px;border-radius:4px;word-break:break-all}}
    .ok{{color:#059669;font-weight:600}}</style></head><body>
    <h2><span class="ok">&#10003;</span> Launch token verified - processing started</h2>
    <p>job_id (= jti): <code>{job_id}</code></p>
    <p>SJ user: <code>{claims['sub']}</code></p>
    <p>Scope: <code>{label}</code></p>
    <p>Agreement type: {sj_claims['agreement_type']}</p>
    <hr>
    <p><em>Pulling documents from SharePoint and summarizing now. SJ polls
    GET /api/v1/jobs/{job_id}/deliverables for completion - this page is
    just a confirmation, nothing further happens here.</em></p>
    </body></html>
    """
    return HTMLResponse(content=html)


def _run_legal_companion_resolution(job_id: str, job_dir: str, sj_claims: dict):
    """
    Background-thread entry point kicked off by legal_companion_launch().

    Two launch shapes, told apart by what's actually in the claims, per
    SJ_BUILD_GUIDE.md v3 (C:\\seedJura\\SJ_Handoff_Documentation -
    this is the current, authoritative spec; an earlier draft this
    module was built against assumed `folder_id` pointed straight at a
    folder containing files, which v3 explicitly says doesn't hold):

      - tenant_names and/or suite_name present (the officially specified
        "summarize this lease" launch): §3.2's documented algorithm -
        recursively fuzzy-match folder names under folder_id against
        those signals (attorney folder-naming conventions vary and
        aren't guaranteed to cleanly contain either signal), find the
        tenant's folder, then run the pipeline on everything under it.
      - neither present (a property-level "summarize grouped by tenant"
        launch - NOT in SJ_BUILD_GUIDE.md v3 at all; this is new ground
        inferred from one real sample token plus the real folder
        structure it resolved to, not a confirmed SJ contract): if
        folder_id's top level has a child folder literally named
        "Tenants", fan out one job per subfolder under it. This
        convention is specific to what one real property's folder
        happened to look like - confirm with SJ before relying on it
        generalizing to every property.

    Either way, if neither signals nor a literal "Tenants" folder lead
    anywhere, falls back to treating the whole resolved folder as one
    tenant's document set directly (handles folder_id already pointing
    straight at a tenant's own folder).
    """
    from app import _save_meta, _load_meta, WORK_DIR  # noqa: PLC0415

    def _fail(message: str):
        meta = _load_meta(job_dir) or {}
        meta["status"] = "error"
        meta["error"] = message
        meta["error_kind"] = "legal_companion_graph"
        meta.setdefault("phases", {})["resolve_folder"] = "failed"
        _save_meta(job_dir, meta)

    try:
        root_item = graph_client.resolve_share_link(sj_claims["folder_id"])
    except Exception as e:
        _fail(f"Could not resolve the shared folder via Microsoft Graph: {e}")
        return

    if "folder" not in root_item:
        _fail("folder_id did not resolve to a folder (resolved to a single file)")
        return

    drive_id = root_item["parentReference"]["driveId"]
    root_id = root_item["id"]

    try:
        top_children = graph_client.list_children(drive_id, root_id)
    except Exception as e:
        _fail(f"Could not list the shared folder's contents via Microsoft Graph: {e}")
        return

    tenants_folder = next(
        (c for c in top_children if "folder" in c and c.get("name", "").strip().lower() == "tenants"),
        None,
    )

    meta = _load_meta(job_dir) or {}
    meta.setdefault("phases", {})["resolve_folder"] = "done"
    agreement_type = sj_claims.get("agreement_type", "lease")
    sj_user = sj_claims.get("sub", "")
    tenant_names = sj_claims.get("tenant_names")
    suite_name = sj_claims.get("suite_name")

    if tenant_names or suite_name:
        # ---- Tenant-level, per SJ_BUILD_GUIDE.md v3 §3.2 ----
        meta["mode"] = "legal_companion_tenant"
        _save_meta(job_dir, meta)

        # Search within the Tenants/ folder specifically when it exists
        # (smaller, more reliable search space, and only the DIRECT
        # children need scoring - the tenant's own subfolder name is the
        # match target, so max_depth=0 avoids recursing into every one
        # of potentially 100+ tenant folders just to compare names, which
        # is what made this take unworkably long the first time around).
        # Otherwise fall back to the full recursive search the spec
        # describes, since v3 is explicit that folder structures vary by
        # attorney and a "Tenants" convention can't be assumed.
        if tenants_folder:
            search_root_id, search_depth = tenants_folder["id"], 0
        else:
            search_root_id, search_depth = root_id, 6
        result = graph_client.find_tenant_folder(drive_id, search_root_id, tenant_names, suite_name, max_depth=search_depth)

        best, best_score, candidates = result["best"], result["best_score"], result["candidates"]
        runner_up_score = candidates[1][0] if len(candidates) > 1 else -1
        if best is None or best_score < 70 or (best_score - runner_up_score) < 5:
            # Ambiguous or no confident match. SJ_BUILD_GUIDE.md v3 §3.2
            # step 4 says this becomes a human-review item inside LC's
            # own embedded UI - that UI doesn't exist yet (see module
            # docstring), so this fails loudly with the candidate list
            # rather than guessing wrong or hanging forever.
            top = [{"name": c[1].get("name"), "score": c[0]} for c in candidates[:5]]
            _fail(
                f"Could not confidently match tenant_names={tenant_names!r} "
                f"suite_name={suite_name!r} to a folder (best_score={best_score}). "
                f"Top candidates: {top}. This would be a human-review prompt in "
                f"LC's embedded UI once that's built; for now it's a hard failure."
            )
            return

        label = (tenant_names or [None])[0] or suite_name or best.get("name") or "tenant"
        purpose = f"Legal Companion handoff - tenant: {label}"
        _collect_download_and_run(job_id, job_dir, drive_id, best["id"], sj_user, purpose, agreement_type)
        return

    if tenants_folder is None:
        # ---- No tenant signals AND no Tenants/ convention: fall back to
        # treating the whole resolved folder as one tenant's docs ----
        meta["mode"] = "legal_companion_tenant"
        _save_meta(job_dir, meta)

        label = root_item.get("name") or "tenant"
        purpose = f"Legal Companion handoff - tenant: {label}"
        _collect_download_and_run(job_id, job_dir, drive_id, root_id, sj_user, purpose, agreement_type)
        return

    # ---- Property-level: fan out one job per tenant subfolder ----
    # (unconfirmed-with-SJ convention - see function docstring). The one
    # Graph call below (listing Tenants/'s own children) is cheap and
    # synchronous; everything per-tenant after that (recursively
    # searching that tenant's own folder for documents, downloading them,
    # running the pipeline) happens in its OWN thread, kicked off
    # immediately and not waited on here - a property can have well over
    # a hundred tenant subfolders, and doing all of that serially in this
    # one orchestrator thread (the first version of this code did) meant
    # the parent job reported zero progress until the entire batch's
    # worth of Graph listing calls and downloads had all finished.
    meta["mode"] = "legal_companion_property"
    _save_meta(job_dir, meta)
    try:
        tenant_candidates = graph_client.list_children(drive_id, tenants_folder["id"])
    except Exception as e:
        _fail(f"Could not list the Tenants folder: {e}")
        return

    tenant_jobs = []
    skipped_entries = []
    for entry in tenant_candidates:
        if "folder" not in entry:
            skipped_entries.append({"name": entry.get("name"), "reason": "not a folder"})
            continue
        name = entry.get("name", "")
        if name.strip().startswith("_"):
            # Observed in the real folder tree: a catch-all like
            # "_2026_ALL_Lease_Amendments" that isn't itself a tenant.
            # Leading-underscore is a heuristic, not a confirmed SJ
            # convention - flag rather than silently guess further.
            skipped_entries.append({"name": name, "reason": "leading underscore - assumed non-tenant catch-all, not processed"})
            continue

        child_job_id = str(uuid.uuid4())[:8]
        child_job_dir = os.path.join(WORK_DIR, child_job_id)
        os.makedirs(child_job_dir, exist_ok=True)

        child_purpose = f"Legal Companion handoff - property {sj_claims.get('property_id') or ''} - tenant: {name}"
        child_meta = {
            "job_id": child_job_id,
            "mode": "multi_file",
            "parent_legal_companion_job": job_id,
            "tenant_label": name,
            "folder_path": f"{sj_claims['folder_id']} :: Tenants/{name}",
            "preparer": sj_user,
            "purpose": child_purpose,
            "status": "processing",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "phases": {},
            "documents": [],
        }
        _save_meta(child_job_dir, child_meta)

        thread = threading.Thread(
            target=_collect_download_and_run,
            args=(child_job_id, child_job_dir, entry["parentReference"]["driveId"], entry["id"], sj_user, child_purpose, agreement_type),
            daemon=True,
        )
        thread.start()

        tenant_jobs.append({"tenant": name, "job_id": child_job_id})

    meta["tenant_jobs"] = tenant_jobs
    meta["skipped_entries"] = skipped_entries
    if not tenant_jobs:
        meta["status"] = "error"
        meta["error"] = "No tenant subfolders under Tenants/ produced a processable job"
        meta["error_kind"] = "legal_companion_graph"
    _save_meta(job_dir, meta)


def _require_service_key(x_service_key: Optional[str]):
    if not x_service_key or x_service_key != LC_DELIVERABLES_API_KEY:
        raise HTTPException(401, "Invalid or missing x-service-key")


def _deliverable_files_for_meta(job_id: str, meta: dict, job_dir: str, tenant: Optional[str] = None) -> list:
    """Build the files[] entries (per SJ_BUILD_GUIDE.md §3.3's docx/xml
    shape) for a single completed job's own meta - shared by the plain
    job endpoint and the per-tenant endpoint below."""
    files = []
    for kind, filename_key in (("docx", "output_filename"), ("xml", "xml_filename"), ("json", "json_filename")):
        filename = meta.get(filename_key)
        if not filename:
            continue
        path = os.path.join(job_dir, filename) if not os.path.isabs(filename) else filename
        size = os.path.getsize(path) if os.path.exists(path) else None
        content_type = {
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "xml": "application/xml",
            "json": "application/json",
        }[kind]
        entry = {
            "kind": kind, "filename": filename,
            "content_type": content_type,
            "size_bytes": size,
        }
        if tenant is not None:
            entry["tenant"] = tenant
            entry["fetch_url"] = f"/api/v1/jobs/{job_id}/tenants/{tenant}/deliverables/{kind}"
        files.append(entry)
    return files


@router.get("/api/v1/jobs/{job_id}/deliverables")
def get_deliverables_status(job_id: str, x_service_key: Optional[str] = Header(None)):
    """SJ_BUILD_GUIDE.md §3.3 - polling endpoint SJ calls roughly every 60s.

    Handles two shapes:
      - A plain job (tenant-level launch, or any ordinary multi_file job):
        same contract as before - status + docx/xml files once complete.
      - A property-level launch (mode == legal_companion_property): this
        job_id is the PARENT of one child job per tenant. This half of the
        contract is new ground SJ_BUILD_GUIDE.md never anticipated (it has
        no concept of a grouped/multi-tenant job) - status is aggregated
        across every child, and each file entry carries which tenant it
        belongs to plus a fetch_url for the new per-tenant endpoint below.
        Worth confirming with SJ once they build a real poller against
        this, rather than assuming this shape is final.
    """
    _require_service_key(x_service_key)
    job_id = _safe_job_id(job_id)

    from app import WORK_DIR, _load_meta  # noqa: PLC0415
    job_dir = os.path.join(WORK_DIR, job_id)
    meta = _load_meta(job_dir)
    if not meta:
        raise HTTPException(404, "Unknown job_id")

    if meta.get("mode") == "legal_companion_property":
        tenant_jobs = meta.get("tenant_jobs", [])
        resolving = meta.get("phases", {}).get("resolve_folder") != "done"

        if meta.get("status") == "error" and not tenant_jobs:
            # Resolution itself failed before any tenant job could start.
            return JSONResponse({
                "job_id": job_id, "status": "error",
                "agreement_type": meta.get("sj_claims", {}).get("agreement_type", "lease"),
                "files": [],
                "metadata": {"note": meta.get("error", "Property-level resolution failed"), "tenants": []},
            })

        files = []
        tenant_statuses = []
        any_still_processing = resolving
        for tj in tenant_jobs:
            child_dir = os.path.join(WORK_DIR, tj["job_id"])
            child_meta = _load_meta(child_dir) or {}
            child_status = child_meta.get("status", "processing")
            if child_status not in ("complete", "error"):
                any_still_processing = True
            if child_status == "complete":
                files.extend(_deliverable_files_for_meta(job_id, child_meta, child_dir, tenant=tj["tenant"]))
            tenant_statuses.append({
                "tenant": tj["tenant"], "job_id": tj["job_id"], "status": child_status,
                "error": child_meta.get("error") if child_status == "error" else None,
            })

        external_status = "processing" if any_still_processing else "complete"

        return JSONResponse({
            "job_id": job_id,
            "status": external_status,
            "agreement_type": meta.get("sj_claims", {}).get("agreement_type", "lease"),
            "files": files,
            "metadata": {
                "note": "Property-level grouped-by-tenant contract - new, not yet confirmed with SJ.",
                "tenants": tenant_statuses,
                "skipped_entries": meta.get("skipped_entries", []),
            },
        })

    # ---- Plain job (tenant-level launch, or any ordinary job) ----
    internal_status = meta.get("status", "")
    if internal_status == "complete":
        external_status = "complete"
    elif internal_status == "error":
        external_status = "error"
    else:
        external_status = "processing"

    files = _deliverable_files_for_meta(job_id, meta, job_dir) if external_status == "complete" else []

    return JSONResponse({
        "job_id": job_id,
        "status": external_status,
        "agreement_type": meta.get("sj_claims", {}).get("agreement_type") or meta.get("agreement_type", "lease"),
        "files": files,
        "metadata": {},
    })


def _serve_deliverable(job_dir: str, meta: dict, kind: str):
    from fastapi.responses import FileResponse

    if kind not in ("docx", "json", "xml"):
        raise HTTPException(400, "kind must be one of: docx, json, xml")
    if meta.get("status") != "complete":
        raise HTTPException(409, f"Job is not complete yet (status: {meta.get('status')})")

    filename_key = {"docx": "output_filename", "xml": "xml_filename", "json": "json_filename"}[kind]
    filename = meta.get(filename_key)
    if not filename:
        raise HTTPException(404, f"No {kind} deliverable recorded for this job")
    path = os.path.join(job_dir, filename) if not os.path.isabs(filename) else filename
    if not os.path.exists(path):
        raise HTTPException(404, f"{kind} deliverable file is missing on disk")
    return FileResponse(path, filename=filename)


@router.get("/api/v1/jobs/{job_id}/deliverables/{kind}")
def get_deliverable_file(job_id: str, kind: str, x_service_key: Optional[str] = Header(None)):
    """SJ_BUILD_GUIDE.md §3.3 - fetch one finished file's raw bytes, for a
    plain job. For a property-level job_id, use the per-tenant endpoint
    below instead - this route returns 400 pointing at it, since there's
    no single docx/xml to hand back for a job with N tenants."""
    _require_service_key(x_service_key)
    job_id = _safe_job_id(job_id)

    from app import WORK_DIR, _load_meta  # noqa: PLC0415
    job_dir = os.path.join(WORK_DIR, job_id)
    meta = _load_meta(job_dir)
    if not meta:
        raise HTTPException(404, "Unknown job_id")

    if meta.get("mode") == "legal_companion_property":
        tenants = [tj["tenant"] for tj in meta.get("tenant_jobs", [])]
        raise HTTPException(
            400,
            f"job_id {job_id} is a property-level job with {len(tenants)} tenant(s) - "
            f"use GET /api/v1/jobs/{job_id}/tenants/{{tenant}}/deliverables/{kind} instead. "
            f"Known tenants: {tenants}",
        )

    return _serve_deliverable(job_dir, meta, kind)


@router.get("/api/v1/jobs/{job_id}/tenants/{tenant}/deliverables/{kind}")
def get_tenant_deliverable_file(job_id: str, tenant: str, kind: str, x_service_key: Optional[str] = Header(None)):
    """New endpoint (not in SJ_BUILD_GUIDE.md - that doc predates the
    grouped/property-level launch shape): fetch one tenant's finished
    file from within a property-level job's batch."""
    _require_service_key(x_service_key)
    job_id = _safe_job_id(job_id)

    from app import WORK_DIR, _load_meta  # noqa: PLC0415
    parent_dir = os.path.join(WORK_DIR, job_id)
    parent_meta = _load_meta(parent_dir)
    if not parent_meta:
        raise HTTPException(404, "Unknown job_id")

    match = next((tj for tj in parent_meta.get("tenant_jobs", []) if tj["tenant"] == tenant), None)
    if not match:
        known = [tj["tenant"] for tj in parent_meta.get("tenant_jobs", [])]
        raise HTTPException(404, f"Unknown tenant {tenant!r} for job_id {job_id}. Known tenants: {known}")

    child_dir = os.path.join(WORK_DIR, match["job_id"])
    child_meta = _load_meta(child_dir)
    if not child_meta:
        raise HTTPException(404, "Tenant's job metadata is missing")

    return _serve_deliverable(child_dir, child_meta, kind)
