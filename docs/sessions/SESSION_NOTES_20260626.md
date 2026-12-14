# Session Notes - 2026-06-26

## Summary
Fixed critical bug where accepted redline changes were not appearing in output documents. Added aggressive analysis mode for non-NDA documents. Added multi-batch processing for large clause sets. Fixed output filename.

## Changes Made

### 1. Fixed Fuzzy Matching in `apply_changes_to_docx` (app.py)
**Problem:** AI returns `document_section` quotes that don't exactly match the original .docx text:
- AI adds trailing `...` (ellipsis)
- Docx uses tab characters (e.g., `Assignment\t.`) that AI omits
- AI quotes from PII-redacted text with `[REDACTED]` tokens

**Fix:** Multi-level fuzzy matching:
1. Strip trailing `...`/`…` from find text
2. Normalize whitespace (tabs → spaces, collapse multiples)
3. Normalize whitespace before punctuation (`Assignment .` → `Assignment.`)
4. Fall back to word-anchor matching for `[REDACTED]` cases
5. Added `_find_actual_span()` helper to map normalized matches back to original text

### 2. Fixed Output Download Filename (app.py + index.html)
**Problem:** Downloaded files named `redline_docx` instead of meaningful name.

**Fix:**
- Backend: `download_file()` builds filename from original input name + `_Redlined`/`_Clean` suffix
- Frontend: `dl()` parses `Content-Disposition` header (including `filename*=utf-8''` encoding)

### 3. Created DATABASE_SETUP.md
Documentation for tester: how to connect AI Attorney to real SeedJura SQL Server instead of SQLite fallback. Covers required tables, connection string, API endpoints, validation queries.

### 4. Aggressive Prompt for Non-NDA Documents (app.py)
**Problem:** PSA documents only finding 10 issues despite 99 provisions. AI too lenient.

**Fix:** Two prompt modes:
- **NDA**: Standard — only flag genuine gaps or materially weaker protections
- **Non-NDA (PSA, Lease, etc.)**: Aggressive — flag any language weaker, vaguer, or less protective than approved clause. "Close enough" is not acceptable.

### 5. Multi-Batch Analysis for Large Clause Sets (app.py)
**Problem:** PSAs have 99 provisions (~36K tokens). Sending all at once caused AI to skim.

**Fix:** `analyze_document()` batches clauses into groups of 25 with separate API calls per batch. Results merged. PSA = 4 passes.

**Cost:** ~$0.39/PSA document (4 calls), ~$0.06/NDA (1 call).

## Files Modified
- `/home/cliff/redact/ai_attorney/app.py` — fuzzy matching, download filename, aggressive prompt, multi-batch
- `/home/cliff/redact/ai_attorney/static/index.html` — download filename parsing
- `/home/cliff/redact/DATABASE_SETUP.md` — new file

## Backups
- `/home/cliff/redact/backups/app_20260626_110442.py` (fuzzy matching fix only)
- `/home/cliff/redact/backups/index_20260626_110442.html`
- `/home/cliff/redact/backups/app_20260626_115304.py` (latest — all fixes including multi-batch + aggressive prompt)
- `/home/cliff/redact/backups/index_20260626_115304.html` (latest — download filename fix)

## Testing Notes
- NDA documents: changes apply correctly, ~6 findings typical
- PSA documents: changes now apply correctly, 15+ findings with multi-batch
- Service MUST be fully restarted (kill old process) after code changes — `--reload` can fail with "Address already in use"

## Service Startup
```bash
# Kill everything on port 8081 first
fuser -k 8081/tcp 2>/dev/null; sleep 2
rm -rf /home/cliff/redact/ai_attorney/__pycache__
cd ~/redact/ai_attorney
python3 -m uvicorn app:app --host 0.0.0.0 --port 8081 --reload > /tmp/ai_attorney.log 2>&1 &
```
