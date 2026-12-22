"""
Microsoft Graph client - the piece legal_companion.py previously stubbed
out as "awaiting_onedrive_integration".
=============================================================================
Resolves the SharePoint/OneDrive sharing links SJ hands us in the launch
JWT's `folder_id` claim, lists folder contents, and downloads file bytes.

Auth model (confirmed against SJ's real tenant, not just the design doc):
app-only Graph access via client-credentials grant against an Azure AD
app registration ("SeedJura Legal Intelligence") that SJ's tenant admin
has already granted Files.ReadWrite.All to. SJ owns and manages that
grant - this module only consumes it. Three values are needed, none of
which this module can generate itself (unlike SJ_LC_JWT_SECRET /
LC_DELIVERABLES_API_KEY in legal_companion.py, which are ours to mint):

  - LC_GRAPH_TENANT_ID
  - LC_GRAPH_CLIENT_ID
  - LC_GRAPH_CLIENT_SECRET

Resolved via env var first, then a persisted file (same secrets-dir
convention legal_companion.py uses), and a clear error if genuinely
missing - there's no sensible auto-generated fallback for a credential
that Azure AD issued, not us.
"""

import os
import time
import random
import base64
import threading
from typing import List, Optional

import httpx


_SECRETS_DIR_CANDIDATES = [
    r"C:\seedJura",
    os.path.dirname(os.path.abspath(__file__)),
    os.path.expanduser("~"),
]

_GRAPH_BASE = "https://graph.microsoft.com/v1.0"
_SUPPORTED_EXT = {".pdf", ".docx", ".doc", ".txt"}


class GraphAuthError(RuntimeError):
    """Raised when Graph token acquisition or any Graph API call fails."""


# =============================================================================
# RETRY/BACKOFF - Graph throttling (429) and transient server errors
# =============================================================================
# A property-level launch can make dozens of Graph calls in quick
# succession (list every tenant subfolder, then recursively list +
# download every tenant's own documents - see legal_companion.py's
# collect_documents/_download_to_sources). Before this, a single 429
# from Graph on ANY of those calls failed that tenant's job outright with
# no retry at all. Every Graph call in this module now goes through
# _request_with_retry instead of a bare httpx call.
_MAX_RETRIES = 5
_BASE_BACKOFF_SEC = 1.0
_MAX_BACKOFF_SEC = 30.0
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _sleep_before_retry(attempt: int, retry_after_header: Optional[str]) -> None:
    """Graph's own throttling guidance: honor `Retry-After` (seconds) when
    present. Otherwise exponential backoff from _BASE_BACKOFF_SEC, capped
    at _MAX_BACKOFF_SEC, with a little jitter so multiple tenants being
    retried at once (common right after a shared rate limit trips) don't
    all retry in lockstep."""
    if retry_after_header:
        try:
            wait = float(retry_after_header)
        except ValueError:
            wait = _BASE_BACKOFF_SEC * (2 ** attempt)
    else:
        wait = _BASE_BACKOFF_SEC * (2 ** attempt)
    time.sleep(min(wait, _MAX_BACKOFF_SEC) + random.uniform(0, 0.25))


def _request_with_retry(method: str, url: str, **kwargs) -> httpx.Response:
    """
    Drop-in replacement for a bare httpx.request/get call against Graph
    (or the token endpoint), with retry/backoff for throttling (429) and
    transient server errors (5xx), plus brief transport-level hiccups
    (connection reset, timeout). Gives up after _MAX_RETRIES retries and
    returns the last response as-is (even if still a failing status) so
    every existing caller's own `if resp.status_code != 200: raise
    GraphAuthError(...)` keeps working completely unchanged - it just
    fires less often now.
    """
    attempt = 0
    while True:
        try:
            resp = httpx.request(method, url, **kwargs)
        except httpx.TransportError:
            if attempt >= _MAX_RETRIES:
                raise
            _sleep_before_retry(attempt, None)
            attempt += 1
            continue

        if resp.status_code not in _RETRYABLE_STATUS or attempt >= _MAX_RETRIES:
            return resp

        _sleep_before_retry(attempt, resp.headers.get("Retry-After"))
        attempt += 1


def _load_required_secret(env_var: str, filename: str, label: str) -> str:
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
    raise GraphAuthError(
        f"{label} not found. Set the {env_var} environment variable, or "
        f"place it in a file named '{filename}' in one of: "
        f"{', '.join(_SECRETS_DIR_CANDIDATES)}. This is an Azure AD "
        f"app-registration credential issued by SJ's tenant admin - it "
        f"can't be auto-generated the way the JWT/API-key secrets are."
    )


_token_lock = threading.Lock()
_cached_token: Optional[str] = None
_cached_token_expiry: float = 0.0


def _get_access_token() -> str:
    """App-only Graph token via client-credentials grant, cached until ~60s
    before expiry (tokens are issued for ~1hr)."""
    global _cached_token, _cached_token_expiry
    with _token_lock:
        if _cached_token and time.time() < _cached_token_expiry - 60:
            return _cached_token

        tenant_id = _load_required_secret("LC_GRAPH_TENANT_ID", "lc_graph_tenant_id.txt", "Graph tenant ID")
        client_id = _load_required_secret("LC_GRAPH_CLIENT_ID", "lc_graph_client_id.txt", "Graph client ID")
        client_secret = _load_required_secret("LC_GRAPH_CLIENT_SECRET", "lc_graph_client_secret.txt", "Graph client secret")

        token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
        resp = _request_with_retry(
            "POST",
            token_url,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
            timeout=30.0,
        )
        if resp.status_code != 200:
            raise GraphAuthError(f"Graph token request failed ({resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        _cached_token = data["access_token"]
        _cached_token_expiry = time.time() + int(data.get("expires_in", 3600))
        return _cached_token


def _headers() -> dict:
    return {"Authorization": f"Bearer {_get_access_token()}"}


def _encode_share_url(share_url: str) -> str:
    """Microsoft's documented algorithm for turning a sharing URL into the
    opaque token the /shares/{id} endpoint expects."""
    b64 = base64.b64encode(share_url.encode("utf-8")).decode("ascii")
    b64 = b64.rstrip("=").replace("/", "_").replace("+", "-")
    return f"u!{b64}"


def resolve_share_link(share_url: str) -> dict:
    """Resolve a SharePoint/OneDrive sharing URL to its driveItem (id, name,
    parentReference.driveId, folder.childCount if it's a folder, etc.)."""
    encoded = _encode_share_url(share_url)
    resp = _request_with_retry("GET", f"{_GRAPH_BASE}/shares/{encoded}/driveItem", headers=_headers(), timeout=30.0)
    if resp.status_code != 200:
        raise GraphAuthError(f"Could not resolve shared folder ({resp.status_code}): {resp.text[:300]}")
    return resp.json()


def list_children(drive_id: str, item_id: str) -> List[dict]:
    """List the immediate children of a drive item (folder), following
    pagination if the folder has more than one page of children."""
    url = f"{_GRAPH_BASE}/drives/{drive_id}/items/{item_id}/children?$top=200"
    items: List[dict] = []
    while url:
        resp = _request_with_retry("GET", url, headers=_headers(), timeout=30.0)
        if resp.status_code != 200:
            raise GraphAuthError(f"Could not list folder contents ({resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        items.extend(data.get("value", []))
        url = data.get("@odata.nextLink")
    return items


def download_item_content(drive_id: str, item_id: str) -> bytes:
    """Download a drive item's raw file bytes."""
    url = f"{_GRAPH_BASE}/drives/{drive_id}/items/{item_id}/content"
    resp = _request_with_retry("GET", url, headers=_headers(), timeout=120.0, follow_redirects=True)
    if resp.status_code != 200:
        raise GraphAuthError(f"Could not download file ({resp.status_code}): {resp.text[:300]}")
    return resp.content


def find_tenant_folder(
    drive_id: str,
    search_root_id: str,
    tenant_names: Optional[List[str]],
    suite_name: Optional[str],
    max_depth: int = 6,
) -> dict:
    """
    SJ_BUILD_GUIDE.md v3 §3.2 step 2: recursively walk the folder tree
    under search_root_id, fuzzy partial-ratio matching every folder name
    against tenant_names/suite_name - attorney-created folder names
    routinely bury the signal inside noise (e.g.
    "Suite 140-200_US Fertility, LLC and Northwest Center for
    Infertility..."), so this is partial-ratio, not exact/substring
    matching.

    Returns {"best": driveItem_or_None, "best_score": int,
    "candidates": [(score, driveItem), ...]} - candidates is the full
    ranked list, sorted highest-first, so a low-confidence/ambiguous
    result can be reported with the actual folder names a human would
    need to disambiguate (there's currently no embedded review UI to
    show this to, per legal_companion.py's module docstring - callers
    should treat a low best_score or a close tie as a hard failure with
    this list in the error message, not a guess).
    """
    try:
        from thefuzz import fuzz
        _score_fn = fuzz.partial_ratio
    except ImportError:
        # Matches engine.py's own defensive fallback for this same
        # dependency - degrade to a crude substring check rather than
        # crashing the whole resolution if thefuzz isn't installed.
        def _score_fn(a, b):
            return 100 if a in b or b in a else 0

    tenant_sigs = [s for s in (tenant_names or []) if s]
    candidates: List[tuple] = []

    if not tenant_sigs and not suite_name:
        return {"best": None, "best_score": 0, "candidates": []}

    def _score(name: str) -> float:
        # Combine (average) whichever signals are present, rather than
        # taking the best of either - a suite code can collide across
        # unrelated tenants (e.g. two different stores both landing on a
        # folder literally named "..._E0010"), which a plain max() can't
        # tell apart since it'd score suite_name alone as a perfect match
        # for BOTH. Averaging requires the tenant_name signal to also
        # line up before a folder can score highly, when both signals
        # are actually provided.
        name_l = name.lower()
        parts = []
        if tenant_sigs:
            parts.append(max(_score_fn(t.lower(), name_l) for t in tenant_sigs))
        if suite_name:
            parts.append(_score_fn(suite_name.lower(), name_l))
        return sum(parts) / len(parts)

    def _walk(item_id: str, depth: int):
        if depth > max_depth:
            return
        try:
            children = list_children(drive_id, item_id)
        except Exception:
            return
        for child in children:
            if "folder" not in child:
                continue
            candidates.append((_score(child.get("name", "")), child))
            _walk(child["id"], depth + 1)

    _walk(search_root_id, 0)
    candidates.sort(key=lambda t: t[0], reverse=True)

    if not candidates:
        return {"best": None, "best_score": 0, "candidates": []}
    return {"best": candidates[0][1], "best_score": candidates[0][0], "candidates": candidates}


def collect_documents(drive_id: str, item_id: str, max_depth: int = 4) -> List[dict]:
    """
    Recursively walk a folder (bounded depth, since we don't know how deep
    a given tenant organizes their own documents - e.g. an "Amendments"
    subfolder) and return every child item that is a file with a
    supported extension (matching multi_file.scan_folder()'s own filter,
    so Graph-sourced and locally-uploaded jobs behave identically).

    Each returned dict has at least: id, name, parentReference.driveId
    (needed by download_item_content).
    """
    found: List[dict] = []

    def _walk(cur_item_id: str, depth: int):
        if depth > max_depth:
            return
        for child in list_children(drive_id, cur_item_id):
            if "folder" in child:
                _walk(child["id"], depth + 1)
            elif "file" in child:
                name = child.get("name", "")
                ext = os.path.splitext(name)[1].lower()
                if ext in _SUPPORTED_EXT:
                    found.append(child)

    _walk(item_id, 0)
    return found
