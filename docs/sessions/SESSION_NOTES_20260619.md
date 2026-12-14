# Session Notes — June 19, 2026

## Summary

Worked on extending the redaction system and testing PSA (Purchase & Sale Agreement) redlining through the AI Attorney web app.

---

## 1. PII Redaction Improvements

**File:** `/home/cliff/redact/ai_attorney/app.py` — `apply_hex_redaction()` function

Added 4 new patterns to Pass 2 (structural patterns):

| Pattern | Type | Example |
|---------|------|---------|
| `\b\d{3}-\d{2}-\d{4}\b` | SSN | 123-45-6789 |
| `\b\d{2}-\d{7}\b` | EIN | 12-3456789 |
| `\b[A-Z][A-Za-z\s&,.'-]{1,30}(?:LLC\|Inc\|Corp\|Associates\|Group\|Partners\|...)` | COMPANY | Marcus Realty Associates, Capital Assets, LLC |
| `(?i)\bP\.?\s*O\.?\s*Box\s+\d+\b` | ADDRESS (P.O. Box) | P.O. Box 1234 |

**Key design note:** COMPANY regex in Pass 2 fires BEFORE Pass 3's person-name catch. This prevents 3-word company names like "Marcus Realty Associates" from getting split into `[REDACTED] Associates`. The COMPANY pattern catches the full name as one unit.

Also noted: there's a duplicate `return redacted, mapping` line at the end of the function (dead code, harmless).

---

## 2. AI Attorney — Fixed Empty Clauses Bug

**Critical bug found and fixed:** The `analyze_document()` function was looking for column `HTML_DATA_TEXT` but the .NET API returns `HTML_DATA`. Result: **all 99 PSA clauses had empty text in the prompt**, so the AI couldn't suggest changes.

**Fix:** Added fallback chain:
```python
html = c.get("HTML_DATA_TEXT") or c.get("htmL_DATA_TEXT") or c.get("HTML_DATA") or c.get("htmL_DATA") or ""
```

Also added HTML tag stripping before building the prompt (saves tokens, cleaner for AI):
```python
text = re.sub(r'<[^>]+>', ' ', html)
text = re.sub(r'&nbsp;', ' ', text)
# etc.
```

---

## 3. AI Attorney — Removed AI Classification, Added User Dropdown

**Problem:** The AI classification call (GPT-4o-mini) was misclassifying documents. A real estate PSA was tagged as "LEASE", pulling 152 wrong clauses instead of 99 PSA clauses. Wastes an API call and gets wrong results.

**Fix:** Removed the `classify_document()` AI call from the processing pipeline. Replaced with a user-selected dropdown on the upload form.

**Files modified:**
- `/home/cliff/redact/ai_attorney/app.py` — Added `form_type` parameter to `/api/upload` endpoint; step 3 now reads `job["form_type"]` instead of calling AI
- `/home/cliff/redact/ai_attorney/static/index.html` — Added document type `<select>` dropdown with all form types (PSA default, NDA, LEASE, OA, MANA, JV, SUBS, GRNTY, EA, BRKR, SRVC, MISC)

---

## 4. SQLite Fallback for Provisions

Added fallback in `process_job()` so that when the .NET API (port 8082) is unreachable, the system queries the local SQLite database at `/home/cliff/redact/delivery/ai_attorney_standalone/provisions.db` for clauses.

---

## 5. PSA Testing — Results & Next Steps

### What we tested:
- Uploaded a PSA extracted from the SeedJura database (form 2578, Sphere Investments / Crestview Holdings, Cabot AR)
- AI returned only 1-2 changes

### Why results were poor:
The document was **SeedJura's own template rendered with data** — it already contains all the approved clause language because it was *built from those clauses*. The AI correctly found almost nothing to change.

### What's needed for proper testing:
A **third-party PSA** (one received from the other side) that's missing protections. These exist in:
- `/home/cliff/redact/redline_project/contracts/Agreement of Sale and Purchase.mhtml`
- `/home/cliff/redact/redline_project/contracts/Real Estate Purchase Agreement.mhtml`
- `/home/cliff/redact/redline_project/contracts/Sale and Purchase Agreement.mhtml`
- `/home/cliff/redact/redline_project/contracts/Real Estate Purchase and Sale Agreement3.mhtml`

These are real third-party documents scraped from SEC filings that should trigger many findings against the 99 PSA approved clauses.

**Next step:** Convert one of those mhtml PSAs to .docx/.txt and upload to the AI Attorney to validate the full PSA redline flow with a document that actually needs changes.

---

## 6. PSA Redline — Architecture Confirmed

The system already handles PSA redlining through the same flow as NDA:
1. User selects "PSA" from dropdown
2. System fetches 99 PSA clauses from `PROV_REPOSITORY` (56 have CRITICAL_CHANGE ≥ 5)
3. AI analyzes document against those clauses
4. Rules engine runs hardcoded checks (e.g., "reasonable attorney's fees")
5. User reviews and applies selected changes

**No separate PSA code path needed** — it's the same pipeline, different clauses from the database.

---

## 7. Services / How to Start

```bash
# Start SQL Server
docker start sqlserver
# Password: SeedJura!Pass123 (sa user, database: SeedJuraTech)

# Start .NET API (port 8082)
cd ~/redact/seedjura_api/bin/Debug/net8.0
ASPNETCORE_URLS="http://0.0.0.0:8082" ASPNETCORE_ENVIRONMENT=Development dotnet SeedJuraAPI.dll &

# Start AI Attorney (port 8083)  
cd ~/redact/ai_attorney
python3 -m uvicorn app:app --host 0.0.0.0 --port 8083 &

# Or use the script:
bash ~/redact/start_services.sh
# (Note: start_services.sh uses port 8081 for AI Attorney, we've been using 8083)
```

---

## 8. Database Quick Reference

- **1,807 total provisions** across 37 form types
- **PSA: 99 clauses** (56 with CRITICAL_CHANGE ≥ 5)
- **NDA: 27 clauses**
- Column for clause text: `HTML_DATA` (not `HTML_DATA_TEXT`)
- Scoring: `CRITICAL_EXIST`, `CRITICAL_CHANGE`, `RISK_LVL_PARTY1`, `RISK_LVL_PARTY2`

---

## Files Modified This Session

| File | Change |
|------|--------|
| `/home/cliff/redact/ai_attorney/app.py` | Added SSN/EIN/COMPANY/PO Box patterns; fixed HTML_DATA column name; stripped HTML from clauses; added SQLite fallback; replaced AI classification with user form_type param |
| `/home/cliff/redact/ai_attorney/static/index.html` | Added document type dropdown to upload form |
| `/home/cliff/redact/TestInput/PSA_Sphere_Investments_Cabot_AR.docx` | Generated test PSA from database (not useful for testing — it's SeedJura's own template) |

---

## Open Items / TODO

1. **Test with third-party PSA** — convert an mhtml from `contracts/` folder and upload
2. **Prompt tuning** — the AI prompt may be too restrictive ("if no clause covers it, skip") when 99 clauses should cover most PSA issues. May need to relax or restructure the prompt for PSA analysis.
3. **max_tokens=4000** may be limiting responses — with 99 clauses to evaluate against an 11K-word doc, the AI may need more output space
4. **Clean up duplicate return statement** in `apply_hex_redaction()`
5. **Consider increasing model** from gpt-4o-mini to gpt-4o for PSA analysis (more complex than NDA)
6. **Hard refresh note** — after HTML changes, browser needs Ctrl+Shift+R to bypass cache
