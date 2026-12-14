# Session Notes — June 24-25, 2026

## Summary

Fixed critical bugs in the AI Attorney web app and significantly improved the PSA redline analysis flow. The system now correctly identifies substantive legal gaps in third-party documents by comparing against approved clause language from the database.

---

## Bugs Fixed

### 1. Variable Shadowing Bug (Critical)
**File:** `ai_attorney/app.py` — `analyze_document()`

The `text` parameter (document text) was being overwritten inside the clause-building loop when stripping HTML from clause content. The AI was receiving the last clause's text instead of the actual document.

**Fix:** Renamed loop variable to `clause_text`.

### 2. JSON Parse Failure
AI responses were being truncated (unterminated strings), causing the parser to return `[]` and show 0 changes.

**Fix:** Added recovery logic that extracts all complete JSON objects from truncated responses.

### 3. KeyError on 'reasoning'
The dedup code accessed `existing["reasoning"]` but AI returns `"issue"` field.

**Fix:** Used `.get()` with proper fallback.

---

## Architecture Changes

### AI Role Redefined
- **Before:** AI wrote replacement legal language (dangerous — invented text)
- **After:** AI only identifies issues and references which clause covers them. Code looks up the actual approved clause text.

**Flow:**
```
Document → PII Redaction → AI identifies gaps (references clause_id) → Code maps clause_id to approved text → User reviews
```

### Model Upgrade
- **Before:** gpt-4o-mini (couldn't handle 47K token prompts well)
- **After:** gpt-4o (precise analysis with large context)

### max_tokens
- **Before:** 4,000 (could only describe 3 changes)
- **After:** 16,000 (room for 20+ findings)

---

## PSA Clause Filtering

### Problem Discovered
The 99 "PSA" clauses in the database contain two distinct agreement types:
- 37 MIPA clauses (Membership Interest Purchase Agreement)
- 62 Real Property PSA clauses

Uploading a real property PSA triggered false positives from MIPA clauses (Operating Agreement references, membership interests, etc.).

### Solution
Split the dropdown into two entries:
- **PSA - Real Property** → 61 clauses (MIPA + APA filtered out)
- **PSA - Membership Interest (MIPA)** → 37 MIPA clauses only

No other form types have this mixed-content problem.

---

## Template Variable Stripping

Clause text in the database contains template variables like `[!@Company_Name]`, `[!@Date_Effective]`, `[*Initial_Deposit]`. These confused the AI into thinking documents were "missing" things that were just template placeholders.

**Fix:** Strip to `___` before sending to AI and before displaying to user.

---

## Prompt Evolution

The AI prompt went through several iterations:

| Version | Problem |
|---------|---------|
| "Find ALL issues" | Too many findings, repeats same clause |
| "Only MATERIAL deficiencies" | Too conservative, only 4-5 findings |
| "Evaluate EVERY clause, skip if already covered" | Best balance — 8-10 findings |

Final prompt key rules:
1. Evaluate every clause systematically
2. Each clause_id appears only once
3. If document already achieves same legal effect (even with different wording), do NOT flag
4. Do not flag formatting or stylistic differences
5. `document_section` must be verbatim quote from document

---

## Current Results (PSA - Real Property)

Tested with two third-party PSAs. Typical output:
- **8-10 findings** per document
- **1-2 false positives** (AI doing literal matching instead of legal-effect matching)
- **Good substantive findings:** holdback escrow, specific performance remedies, confidentiality exclusions, expanded disclosure recipients, liquidated damages
- **Rules engine:** catches "reasonable attorney's fees", "commercially reasonable efforts", expanded disclosure recipients deterministically

---

## System Status

### Services
| Service | Port | Purpose |
|---------|------|---------|
| SQL Server (Docker) | 1433 | Clause database (1,807 provisions) |
| SeedJura .NET API | 8082 | Serves clauses from PROV_REPOSITORY |
| AI Attorney | 8081 | Upload → Analyze → Review → Apply |

### Start Command
```bash
docker start sqlserver
bash ~/redact/start_services.sh
# Note: start_services.sh uses port 8081 for AI Attorney
```

### Files Modified This Session
| File | Changes |
|------|---------|
| `ai_attorney/app.py` | Variable shadowing fix, model→gpt-4o, max_tokens→16000, prompt rewrite (AI identifies only), JSON recovery, template var stripping, PSA/MIPA filtering, dedup logic |
| `ai_attorney/static/index.html` | Split PSA into "Real Property" and "MIPA" dropdown options |

---

## Known Remaining Issues

1. **1-2 false positives per run** — AI sometimes flags clauses the document already covers with different wording (e.g., "email" vs "electronic mail", specific performance already present)
2. **Cost:** gpt-4o with 47K token prompts costs ~$0.50-0.70 per document (vs $0.02 with gpt-4o-mini). Acceptable for professional use but worth noting.
3. **Clause text display** — Shows first 300 chars of approved clause. Could be improved with smarter extraction of the relevant portion.
4. **Rules engine finds 0** on most PSAs — the hardcoded patterns (attorney's fees, best efforts, etc.) are NDA-focused. PSA-specific deterministic rules not yet added.

---

## Next Steps

1. **Add PSA-specific rules engine patterns** — common PSA issues that can be caught deterministically
2. **Test with NDA** — verify NDA flow still works correctly with the new architecture
3. **Clause relevance scoring** — use CRITICAL_CHANGE scores from SQL Server to prioritize which clauses to show
4. **Multi-pass for large documents** — if document + clauses exceed context window, batch clauses
5. **Customer review** — get feedback on the 8-10 findings quality from actual attorney
6. **Package updated standalone** — rebuild the standalone zip with these fixes
