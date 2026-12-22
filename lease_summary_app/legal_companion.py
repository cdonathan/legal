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

One launch shape - property-level only
---------------------------------------
Per product decision, LC no longer supports a single-named-tenant launch
("summarize this one lease" via `tenant_names`/`suite_name` fuzzy-matched
against folder names - the shape v3 §2.1/§3.2 actually documents,
implemented by graph_client.find_tenant_folder). Every launch now carries
`property_id` + `folder_id` and means "summarize every tenant in this
property": if `folder_id`'s top level has a child folder literally named
"Tenants" containing subfolders, fan out one independent job per
subfolder, so one slow/stuck tenant can't block the rest of the property.
The parent job_id (== jti) tracks the set of per-tenant child job_ids; SJ
polls the parent and gets back one set of deliverables per tenant.

This is NOT in SJ_BUILD_GUIDE.md v3 at all - v3 only documents the
single-tenant shape above, which this module no longer uses. The
`Tenants/` convention itself is still new ground, inferred from one real
sample property's folder structure, not a confirmed SJ contract - if a
property's root folder has no such child, resolution fails loudly
(reporting the real top-level folder names) rather than guessing.
graph_client.find_tenant_folder is kept but currently unused by this
module - it implemented the retired tenant-matching step, not the
discovery of which subfolders under `Tenants/` are real tenants (that
part doesn't need fuzzy name-matching at all: every subfolder found
there simply IS a tenant, whatever it's named).

Known gap (not addressed by this module): the pipeline's own
pre-existing handwriting-verification pause's embedded HITL now exists
(see legal_companion.html / /legal-companion/ui-status/{job_id}) but a
property whose root has no `Tenants/` folder still just fails the whole
launch rather than offering any human review of the real folder list.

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
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import jwt as pyjwt
from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

import graph_client


# =============================================================================
# PROPERTY FAN-OUT CONCURRENCY CAP
# =============================================================================
# Product decision: don't run every tenant in a property at once. A
# 137-tenant property previously fired off 137 raw threads simultaneously,
# all hitting Microsoft Graph and Bedrock at the same time (Graph throttles
# under load, and each tenant's own pipeline can itself open up to 4 more
# concurrent Bedrock calls internally - see engine.py's own
# ThreadPoolExecutor(max_workers=4) batch-extraction/interpretation steps -
# so "N tenants at once" is worst-case N*4 concurrent Bedrock calls, not N).
# A reasonable, bounded amount of concurrency plus an honest "this takes
# time" expectation surfaced in the UI is the chosen trade-off over either
# unbounded parallelism or processing one tenant at a time.
#
# A single, process-wide, persistent pool (not one per launch) so the cap
# protects Graph/Bedrock as resources shared across every simultaneous
# property launch, not just within one. Submission is non-blocking
# regardless of how full the pool is, preserving the existing
# fire-and-forget orchestrator-thread behavior.
_PROPERTY_FANOUT_CONCURRENCY = int(os.environ.get("LC_PROPERTY_FANOUT_CONCURRENCY", "5"))
_tenant_pool = ThreadPoolExecutor(
    max_workers=_PROPERTY_FANOUT_CONCURRENCY, thread_name_prefix="lc-tenant"
)


def _run_queued_tenant_job(job_id: str, job_dir: str, drive_id: str, item_id: str,
                            preparer: str, purpose: str, agreement_type: str):
    """
    Pool worker: flips a tenant job from "queued" (sitting behind the
    concurrency cap, nothing started yet) to "processing" the instant it
    actually gets a pool slot, and records started_at/finished_at
    wall-clock timestamps around the real work - purely for the "roughly
    how much longer" estimate /legal-companion/ui-status/{job_id} reports
    for the property-overview UI; doesn't touch the pipeline itself.
    """
    from app import _save_meta, _load_meta  # noqa: PLC0415

    meta = _load_meta(job_dir) or {}
    meta["status"] = "processing"
    meta["started_at"] = time.time()
    _save_meta(job_dir, meta)
    try:
        _collect_download_and_run(job_id, job_dir, drive_id, item_id, preparer, purpose, agreement_type)
    finally:
        # Note: if this tenant paused for human verification mid-pipeline,
        # that wait time is included here too (the blocking wait lives
        # inside _collect_download_and_run's own call chain) - the
        # resulting per-tenant "duration" can overstate pure processing
        # time when a human took a while to respond. Acceptable for a
        # rough estimate; not worth the complexity of excluding it.
        meta2 = _load_meta(job_dir) or {}
        meta2["finished_at"] = time.time()
        _save_meta(job_dir, meta2)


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

@router.get("/legal-companion/launch")
def legal_companion_launch(token: str = Query(...)):
    """
    SJ_BUILD_GUIDE.md §2.2 - verifies the launch JWT SJ's backend minted
    and redirected the user's browser to, then creates a job keyed by the
    token's own `jti` (see module docstring for why), kicks off real
    document processing in the background, and redirects the browser into
    the embedded progress/HITL/report UI (legal_companion.html) for that
    job_id.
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

    # Required claims: sub/folder_id/jti/exp, plus property_id now that
    # every launch is property-level (per product decision - see module
    # docstring). tenant_names/suite_name are no longer part of the
    # contract at all; if a stray token still carries them, they're
    # simply ignored below rather than rejected.
    required = ["sub", "folder_id", "jti", "property_id"]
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
        "property_id": claims["property_id"],
        "agreement_type": claims.get("agreement_type", "lease"),
    }

    job_meta = {
        "job_id": job_id,
        "mode": "legal_companion_property",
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

    # Hand the browser off to the embedded progress/HITL/report UI
    # (legal_companion.html, served statically) rather than dead-ending on
    # a static confirmation page. That page polls GET
    # /legal-companion/ui-status/{job_id} to render progress, the human
    # verification form, and - once complete - the download buttons and
    # the "Return to SeedJura" link (built from sj_claims["return_url"]
    # recorded above). SJ's own polling of
    # GET /api/v1/jobs/{job_id}/deliverables is unaffected by this - that
    # contract doesn't involve this browser at all.
    return RedirectResponse(url=f"/legal_companion.html?job={job_id}", status_code=302)


def _run_legal_companion_resolution(job_id: str, job_dir: str, sj_claims: dict):
    """
    Background-thread entry point kicked off by legal_companion_launch().

    Property-level only (per product decision - see module docstring):
    folder_id's top level must have a child folder literally named
    "Tenants" containing one subfolder per tenant; fan out one
    independent job per subfolder under it. This convention is specific
    to what one real property's folder happened to look like - not a
    confirmed SJ contract yet - so if no such folder is found, this fails
    LOUDLY with the real top-level folder names rather than guessing (an
    earlier version of this code silently treated the whole property as
    a single tenant's document set in that case, which would have fed
    every tenant's lease to the AI as if they were one document - that
    fallback has been removed).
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
    meta["mode"] = "legal_companion_property"
    _save_meta(job_dir, meta)
    agreement_type = sj_claims.get("agreement_type", "lease")
    sj_user = sj_claims.get("sub", "")

    if tenants_folder is None:
        # No literal "Tenants" child under the property root - fail
        # loudly with the real folder list rather than guessing or
        # silently mis-grouping every tenant's documents as one lease.
        top_names = [c.get("name") for c in top_children if "folder" in c]
        _fail(
            f"Property root folder has no child folder literally named "
            f"'Tenants' - cannot find per-tenant subfolders. Top-level "
            f"folders found: {top_names}. The 'Tenants/' convention is "
            f"confirmed for one real property only - this property's "
            f"structure needs to be reconciled with SJ before this can "
            f"proceed automatically."
        )
        return

    # ---- Fan out one job per tenant subfolder under Tenants/ ----
    # (unconfirmed-with-SJ convention - see function docstring). The one
    # Graph call below (listing Tenants/'s own children) is cheap and
    # synchronous; everything per-tenant after that (recursively
    # searching that tenant's own folder for documents, downloading them,
    # running the pipeline) is SUBMITTED to the bounded _tenant_pool (see
    # top of file) rather than started immediately - only
    # _PROPERTY_FANOUT_CONCURRENCY tenants actually run at once, the rest
    # sit queued. Submission itself is still non-blocking and immediate,
    # so the parent job still reports every tenant's existence right
    # away (just as "queued" instead of "processing") rather than the
    # old behavior of reporting zero progress until an entire serial
    # batch finished.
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
            # Flipped to "processing" by _run_queued_tenant_job the
            # instant this tenant actually gets a _tenant_pool slot - most
            # tenants in a large property will sit here for a while.
            "status": "queued",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "phases": {},
            "documents": [],
            # Carried down from the parent launch so legal_companion.html
            # can render a working "Return to SeedJura" link even if a
            # user lands on this child job's own URL directly (e.g. a
            # bookmarked/refreshed tab) rather than via the property
            # overview screen, which also has the parent's return_url.
            "return_url": sj_claims.get("return_url"),
        }
        _save_meta(child_job_dir, child_meta)

        _tenant_pool.submit(
            _run_queued_tenant_job,
            child_job_id, child_job_dir, entry["parentReference"]["driveId"], entry["id"],
            sj_user, child_purpose, agreement_type,
        )

        tenant_jobs.append({"tenant": name, "job_id": child_job_id})

    meta["tenant_jobs"] = tenant_jobs
    meta["skipped_entries"] = skipped_entries
    if not tenant_jobs:
        meta["status"] = "error"
        meta["error"] = "No tenant subfolders under Tenants/ produced a processable job"
        meta["error_kind"] = "legal_companion_graph"
    _save_meta(job_dir, meta)


# =============================================================================
# BROWSER-FACING STATUS - polled by legal_companion.html
# =============================================================================
# Distinct from the /api/v1/jobs/... endpoints below: those are SJ's
# BACKEND polling with LC_DELIVERABLES_API_KEY. This one is polled by the
# END USER'S OWN BROWSER after /legal-companion/launch redirects it here -
# no service key is required or available to it. Knowledge of the job_id
# (handed to the browser only via the one-time JWT redirect) is itself
# the capability, the same trust model /api/status/{job_id} already uses.

def _job_ui_status(job_id: str, meta: dict) -> dict:
    """Shape a single ordinary job's meta.json (a tenant-level launch, or
    one tenant's child job inside a property-level fan-out) into what
    legal_companion.html needs to render progress / HITL / the finished
    report - a trimmed, stable subset of /api/status/{job_id}'s own
    (internal, meta.json-shaped) response."""
    sj_claims = meta.get("sj_claims") or {}
    return {
        "kind": "job",
        "job_id": job_id,
        "status": meta.get("status", "processing"),
        "phases": meta.get("phases", {}),
        "error": meta.get("error"),
        "error_kind": meta.get("error_kind"),
        "verification_items": meta.get("verification_items", []),
        "return_url": sj_claims.get("return_url") or meta.get("return_url"),
        "tenant_label": meta.get("tenant_label"),
        "parent_job_id": meta.get("parent_legal_companion_job"),
    }


@router.get("/legal-companion/ui-status/{job_id}")
def get_ui_status(job_id: str):
    """
    Polled by legal_companion.html every ~1.5s. Returns a shape uniform
    enough for the frontend to branch on `kind` alone:

      - kind == "job": an ordinary single job (tenant-level launch, or one
        tenant's child job within a property-level fan-out) - phases,
        status, verification_items, return_url. Same contract whether the
        job is top-level or a property's child, so the UI can reuse one
        code path for both.
      - kind == "property": a property-level parent job - the fan-out's
        own resolve status plus every known tenant child's own status, so
        the UI can render one row per tenant without polling N child
        job_ids itself.
    """
    job_id = _safe_job_id(job_id)
    from app import WORK_DIR, _load_meta  # noqa: PLC0415
    job_dir = os.path.join(WORK_DIR, job_id)
    meta = _load_meta(job_dir)
    if not meta:
        raise HTTPException(404, "Unknown job_id")

    if meta.get("mode") != "legal_companion_property":
        return JSONResponse(_job_ui_status(job_id, meta))

    sj_claims = meta.get("sj_claims") or {}
    tenant_jobs = meta.get("tenant_jobs", [])
    tenants = []
    durations = []  # finished_at - started_at, for tenants that have both
    for tj in tenant_jobs:
        child_dir = os.path.join(WORK_DIR, tj["job_id"])
        child_meta = _load_meta(child_dir) or {}
        child_status = child_meta.get("status", "queued")
        tenants.append({
            "tenant": tj["tenant"],
            "job_id": tj["job_id"],
            "status": child_status,
            "needs_verification": child_status == "needs_verification",
            "error": child_meta.get("error") if child_status == "error" else None,
        })
        started_at = child_meta.get("started_at")
        finished_at = child_meta.get("finished_at")
        if started_at and finished_at and finished_at >= started_at:
            durations.append(finished_at - started_at)

    terminal = {"complete", "error"}
    remaining = sum(1 for t in tenants if t["status"] not in terminal)
    # Rough, honestly-labeled estimate: average how long finished tenants
    # actually took, assume the rest run at the same concurrency cap.
    # Not exact (ignores partially-elapsed in-flight tenants, and a
    # tenant that paused for human verification inflates its own
    # duration - see _run_queued_tenant_job) - good enough for "roughly
    # how much longer", which is the only claim the UI makes.
    avg_duration = (sum(durations) / len(durations)) if durations else None
    estimated_seconds_remaining = None
    if avg_duration and remaining > 0:
        import math
        batches_remaining = math.ceil(remaining / _PROPERTY_FANOUT_CONCURRENCY)
        estimated_seconds_remaining = round(avg_duration * batches_remaining)

    return JSONResponse({
        "kind": "property",
        "job_id": job_id,
        # Only "still working on it" - "failed" is a terminal state the
        # frontend must show as an error, not spin on forever.
        "resolving": meta.get("phases", {}).get("resolve_folder") not in ("done", "failed"),
        "status": meta.get("status"),
        # Only a resolution-level failure (no tenant job ever started) -
        # a single tenant's own failure surfaces on its row instead, not
        # here.
        "error": meta.get("error") if not tenant_jobs else None,
        "return_url": sj_claims.get("return_url"),
        "tenants": tenants,
        "skipped_entries": meta.get("skipped_entries", []),
        "concurrency_limit": _PROPERTY_FANOUT_CONCURRENCY,
        "estimated_seconds_remaining": estimated_seconds_remaining,
    })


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
