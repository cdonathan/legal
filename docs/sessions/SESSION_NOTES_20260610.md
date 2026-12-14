# Session Notes — June 9-10, 2026 (Evening)

## Summary

Packaged two customer deliverables and made a critical AI safety fix to the redline system.

---

## 1. Portal Delivery Package

**Location:** `/home/cliff/redact/delivery/seedjura-portal.zip` (18 KB)

Created a production-ready delivery package for the SeedJura client portal (the Python/FastAPI front end we built for browsing projects and documents).

**What's in it:**
- `app/api.py` — Backend with environment-variable config (no hardcoded credentials)
- `static/index.html` — Self-contained frontend (no build step, no npm)
- `docs/database_queries.sql` — All SQL queries documented for DBA review
- `.env.example` — Configuration template
- `requirements.txt` — fastapi, uvicorn, pymssql (pinned versions)
- `README.md` — Same-server deployment (Windows, alongside .NET app and SQL Server)
- `README_SEPARATE_SERVER.md` — Separate server deployment (Linux or Windows, with firewall/proxy setup)

**Key design decisions:**
- Portal is read-only — only SELECT queries against existing tables
- No schema changes required to their database
- Recommends a dedicated read-only SQL login (`portal_reader`)
- Windows Service via NSSM for production
- Works on same server as their existing .NET app (localhost for DB)

---

## 2. AI Attorney — Strict Clause Enforcement Fix

**Location:** `/home/cliff/redact/ai_attorney/app.py` (modified in place)

**Problem:** The AI was generating its own legal language when suggesting changes. This is dangerous — any deviation from approved clause language can put clients in legal jeopardy.

**Fix:** Rewrote the `analyze_document()` function prompt to enforce:
1. AI may ONLY suggest changes supported by an approved clause from the database
2. Replacement/insertion text MUST use language taken DIRECTLY from approved clauses
3. Use the LEAST WORDS necessary from the clause to fix the issue
4. If no clause covers an issue, do NOT suggest a change — skip entirely
5. Full clause text is now passed (was previously truncated to 200 chars)
6. No artificial limit on number of clauses
7. Added `clause_id` to output for auditability

**Also fixed:** The provisions API returns PascalCase keys (`"Provisions"`, `"Rules"`) but Python was looking for lowercase — so clauses were silently empty. Fixed with fallback key lookup.

**Hardcoded rules engine left intact** (reasonable attorney's fees, expanded disclosure recipients, etc.) — those are deterministic and attorney-approved.

---

## 3. PII Redaction — 3-Pass System

**Location:** `/home/cliff/redact/ai_attorney/app.py` — `apply_hex_redaction()` function

Rewrote the PII redaction to use a 3-pass approach ordered from most specific to broadest catch:

### Pass 1: Blacklist (Known Company Names)
- 580 entries across 5 blacklist files in `/home/cliff/redact/blacklists/`
- Title companies (96): Full ALTA registry — First American, Chicago Title, Fidelity, Stewart, etc.
- Real estate companies (327): Residential (RE/MAX, Keller Williams), commercial (BlackRock, Blackstone, Brookfield), REITs, brokerages, developers, homebuilders
- Law firms (62): Major national + all firms from client database
- Insurance companies (48): Major carriers
- Broker companies (47): CBRE, JLL, Cushman, Newmark, etc.
- **Matching:** Whole-word boundary only, case-insensitive, longest-match-first
- **No fuzzy/substring matching** — exact names only

### Pass 2: Structural Patterns
- EMAIL: standard email regex
- PHONE: US phone formats
- AMOUNT: Dollar amounts ($X,XXX.XX)
- ADDRESS: `[number] [1-2 words] [street suffix]` — tightened to avoid grabbing sentences
- ZIP: 5-digit / 5+4 codes
- DATE: Month DD, YYYY and M/D/Y formats

### Pass 3: Non-Whitelist Catch (Person Names)
- Pattern: Two+ capitalized words (`[A-Z][a-z]+ [A-Z][a-z]+`)
- **Skip if ALL words are in the 16K-word whitelist** (legal/business terms)
- This catches real person names that weren't caught by passes 1 or 2
- Intentionally over-redacts slightly (business names that look like person names) — better than under-redaction

### Design Principle
Over-redaction is acceptable. Under-redaction leaks PII to OpenAI, which is the real risk. The AI sees `[REDACTED]` tokens and works around them.

---

## 3. AI Attorney — Standalone Test Package

**Location:** `/home/cliff/redact/delivery/ai_attorney_standalone.zip` (738 KB)

Created a self-contained package that anyone can run on their laptop without SQL Server, .NET, or Docker.

**What's in it:**
- `app.py` — Complete backend using SQLite instead of SQL Server/.NET API
- `provisions.db` — 1,807 approved clauses exported from production (45 form types)
- `static/index.html` — The change-selection UI
- `start.bat` / `start.sh` — One-click launch scripts
- `requirements.txt` — Python dependencies
- `README.md` — Full installation and usage guide
- `openai_api_key.txt` — API key for testing

**How it works for the tester:**
1. Install Python (any location, just check "Add to PATH")
2. Unzip
3. Double-click `start.bat`
4. Open http://localhost:8083
5. Upload document → review changes → apply → download

**Only requirement:** Python + internet (for OpenAI API calls)

---

## 4. Provision Scoring — All 1,807 Clauses Scored

**Location:** `dbo.PROV_REPOSITORY` in SQL Server, exported to `/home/cliff/redact/delivery/provision_scores.xlsx`

Populated scoring columns for all 1,807 provisions across 45 form types. NDA scores came from the customer's spreadsheet (`dbo_PROV_REPOSITORY-Categories.xlsx`). All other form types scored programmatically using the same logic.

### Scoring Columns

| Column | Range | Meaning |
|--------|-------|---------|
| CRITICAL_EXIST | 0-10 | How critical the clause must be present (10 = must exist) |
| CRITICAL_CHANGE | 0-10 | How aggressively to change if weak |
| RISK_LVL_PARTY1 | 0-5 | Risk to the recipient |
| RISK_LVL_PARTY2 | 0-5 | Risk to the discloser |

### Threshold Rules (Confirmed with Customer)

**Representing: Recipient (default) or Discloser (checkbox)**

| CHANGE Score | Action |
|:---:|--------|
| 8-10 | Always suggest changes |
| 5-7 | Suggest if risk supports it |
| 3-4 | Only suggest if our risk ≥ 4 |
| 1-2 | Never change |

**EXIST score:**
- 10 = Must be present in document
- 6 = Should be present
- 3 = Optional

**Risk determines direction:**
- Our risk high, their risk low → weaken/delete the clause
- Their risk high, our risk low → strengthen/add the clause

### Distribution

| CHANGE | Count | Action |
|:---:|:---:|--------|
| 1-2 | 477 | Never change |
| 3-4 | 492 | Only if high risk |
| 5-7 | 632 | Change if risk supports |
| 8-10 | 179 | Always change |

## 5. Cost Analysis

Estimated OpenAI API costs per document:

| Scenario | gpt-4o-mini | gpt-4o |
|----------|:-----------:|:------:|
| Typical NDA (5 pages, 30 clauses) | $0.002 | $0.04 |
| Large doc (100 pages, 500 clauses, 2 passes) | $0.06 | $0.72 |
| 1,000 typical NDAs/month | $2.50 | $40 |

For documents exceeding the 128K token context window (100+ pages with 500+ clauses), the solution is to split clauses into batches of ~200 per pass and merge results.

---

## 5. Architecture Clarification

Confirmed how the three systems connect:

```
┌─────────────────────────┐     ┌──────────────────────┐
│  SeedJura Portal        │     │  AI Attorney UI      │
│  (port 8080)            │     │  (port 8083)         │
│  Browse docs/projects   │     │  Upload → Review →   │
│                         │     │  Apply changes       │
└────────┬────────────────┘     └────────┬─────────────┘
         │                               │
         │ SQL queries                   │ HTTP /api/provisions
         │                               │
         ▼                               ▼
┌─────────────────────────┐     ┌──────────────────────┐
│  SQL Server             │     │  SeedJura API (.NET) │
│  (port 1433)            │◄────│  (port 8082)         │
│  SeedJuraTech DB        │     │  Serves clauses from │
│  - Documents            │     │  PROV_REPOSITORY     │
│  - Projects             │     └──────────────────────┘
│  - Users                │
│  - Provisions (1,807)   │
└─────────────────────────┘
```

The standalone test package replaces the right side with a local SQLite file.

---

## Files Modified/Created This Session

| File | Action |
|------|--------|
| `/home/cliff/redact/ai_attorney/app.py` | Modified — strict clause enforcement, 3-pass redaction, case fix |
| `/home/cliff/redact/blacklists/` | Created — 5 blacklist files (580 entries total) |
| `/home/cliff/redact/blacklists/matcher.py` | Created — whole-word blacklist matching engine |
| `/home/cliff/redact/redaction_whitelist.txt` | Updated — added PSA legal terms |
| `/home/cliff/redact/delivery/seedjura-portal/` | Created — full portal delivery package |
| `/home/cliff/redact/delivery/seedjura-portal.zip` | Created — 18 KB |
| `/home/cliff/redact/delivery/ai_attorney_standalone/` | Created — standalone test package |
| `/home/cliff/redact/delivery/ai_attorney_standalone.zip` | Created — 738 KB |
| `/home/cliff/redact/delivery/test_documents/PSA/` | Created — 5 PSA test documents |
| `/home/cliff/redact/delivery/provision_scores.xlsx` | Created — all 1,807 clause scores |
| `/home/cliff/redact/backup_20260610.zip` | Created — backup of key files (38 KB) |
| `dbo.PROV_REPOSITORY` | Updated — all 1,807 provisions now scored |

---

## Services Running

| Service | Port | Status |
|---------|------|--------|
| SQL Server (Docker) | 1433 | Running |
| SeedJura .NET API | 8082 | Running |
| AI Attorney | 8083 | Running (testing) |

---

## Next Steps

1. **Test the standalone package** — upload an NDA and verify changes come strictly from approved clauses
2. **Verify clause quality** — check that the AI's suggestions actually use clause language verbatim
3. **Decision on batching** — if 500+ clauses per form type is real, implement the clause-batching logic
4. **Package the redline CLI system** — the batch-processing command-line tool (separate from the web UI) hasn't been packaged yet
5. **Customer handoff** — deliver the portal zip + standalone zip
