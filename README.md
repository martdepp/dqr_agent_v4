# Autonomous Stata DQR Agent

A production-grade agentic system that monitors the GRAD synced shared drive for Stata `.do` files, reviews them for data quality issues, auto-fixes small problems, and inserts `/* DQR */` comments for issues requiring analyst attention.

---

## What it does

| Step | Component | What happens |
|------|-----------|-------------|
| 1 | **File Watcher** | Detects `.do` file creation/modification on shared drive (debounced 3s) |
| 2 | **Intent Analyser** | Claude reads the file + path, determines what it's trying to do |
| 3 | **DQR Review Engine** | LangGraph agent reviews against intent, RAG knowledge base, and programme conventions |
| 4 | **Correction Writer** | Auto-fixes trivial/minor issues; inserts `/* DQR [date]: ... */` for major/critical |
| 5 | **Notifier** | Writes `.dqr_summary.txt` next to the reviewed file; logs to console |

### Issue categories detected

| Category | Examples |
|----------|---------|
| **Duplicates** | `duplicates drop` without prior `duplicates report` |
| **Incomplete records** | Merge without `assert _merge==3` — unmatched HHs silently lost |
| **Missing data** | Sentinel values (99, 999) not replaced; consumption amount missing when flag=Yes |
| **Wrong entries** | Variable name typos (`dep_score` vs `dep_score_en`), self-renames, hardcoded IDs |
| **Merge logic** | Wrong merge type; `nogen` without prior check |
| **Paths** | Hardcoded absolute paths; global name doesn't match cycle (`fy25c3` in FY25C2 file) |
| **Labels** | Generated variables with no `label variable` |
| **Assert logic** | `assert` statements that abort the do-file on real discrepancies |
| **Consumption aggregate** | Wrong annualisation factor; wrong denominator in per-capita calculation |
| **Scoring** | CES-D cutoff on wrong variable; reversed scoring errors |

---

## Project structure

```
stata_dqr_agent/
├── config/
│   ├── settings.py          # pydantic-settings, loads from .env
│   └── logging_config.py    # structured logging
├── tools/
│   ├── schemas.py           # all Pydantic models (DQRIssue, DQRResult, etc.)
│   ├── file_parser.py       # extracts metadata from filename + folder path
│   └── file_watcher.py      # watchdog-based shared drive monitor
├── agent/
│   ├── intent_analyser.py   # Claude reads file, determines intent
│   ├── review_engine.py     # LangGraph: review → classify → validate
│   ├── correction_writer.py # writes fixes and DQR comments into .do file
│   ├── notifier.py          # generates summary, writes .dqr_summary.txt
│   └── pipeline.py          # orchestrates all 5 components
├── rag/
│   └── knowledge_base.py    # ChromaDB + hard-coded programme domain knowledge
├── api/
│   ├── app.py               # FastAPI routes + background job runner
│   └── job_store.py         # thread-safe in-memory job store
├── static/
│   ├── index.html           # Bloomberg-style terminal UI
│   ├── css/terminal.css
│   └── js/terminal.js
├── tests/
│   └── test_agent.py        # unit + integration + smoke tests
├── main.py                  # entry point
├── requirements.txt
└── .env.example
```

---

## Setup

### 1. Install dependencies

```bash
cd stata_dqr_agent
pip install -r requirements.txt
```

### 2. Run — the setup wizard handles everything else

```bash
python main.py
```

On first run, a setup wizard will ask you for:
- Your OpenAI-compatible API key
- Your API base URL (if using a proxy/reseller)
- The path to your GRAD root folder on the shared drive
- The path to your DQR Do-File Templates folder
- Your email address for DQR completion reports

Your answers are saved to `.env` automatically. On every subsequent run the wizard is skipped and the agent starts immediately.

To change your settings later:
```bash
python setup_wizard.py
```

Open **http://localhost:8000** in your browser for the terminal UI.

### Validation thresholds

Programme-specific rules are settings, not hard-coded values. Override the example defaults in `.env`:

| Setting | Default | Used for |
|---|---|---|
| `WINSOR_TAIL` | 0.01 | Share trimmed at each tail when winsorising |
| `MEMBER_ABSENCE_MONTHS` | 6 | Excluding long-absent household members |
| `PARTICIPANT_MIN_AGE` / `PARTICIPANT_MAX_AGE` | 18 / 100 | Age range checks at registration |
| `GROUP_MIN_SIZE` / `GROUP_MAX_SIZE` | 10 / 30 | Savings group size checks |

---

## Using the UI

The Bloomberg-style terminal UI shows:

- **Left panel** — all jobs, colour-coded by status (PENDING / RUNNING / COMPLETE / FAILED)
- **Right panel** — selected job detail: metadata, inferred intent, issue table
- **Bottom bar** — paste any `.do` file path and click **RUN DQR** to trigger a manual review

---

## What gets written to the .do file

### Auto-fixed issues (severity 1–2)
The incorrect code is replaced in-place. A `.do.bak` backup is always created first.

**Example — global name typo:**
```stata
* Before:
global fy25c3_hhentry_grad /Users/...

* After (auto-fixed):
global fy25c2_hhentry_grad /Users/...
```

**Example — ssc install without capture:**
```stata
* Before:
ssc install winsor

* After (auto-fixed):
capture ssc install winsor
```

### Author-action issues (severity 3–4)
A `/* DQR */` comment is inserted **immediately above** the offending line.

```stata
/* DQR 2025-07-15: [VARIABLE_REFERENCE_DEP] depressed_en is classified using 'dep_score'
   but the variable created earlier is 'dep_score_en'. This will produce all-missing
   results. — Author action required */
gen depressed_en = (dep_score > 16)
```

A `.dqr_summary.txt` file is also written next to the reviewed `.do` file.

---

## Adding documents to the knowledge base

Use the API to seed additional protocol documents:

```bash
curl -X POST "http://localhost:8000/kb/add" \
  -H "Content-Type: application/json" \
  -d '{"content": "Your DQR protocol text here...", "source": "protocol_doc"}'
```

---

## Running tests

```bash
# Deterministic tests only (no API key needed)
pytest tests/ -v -k "not Smoke"

# Full suite including smoke test (requires .env)
pytest tests/ -v
```

---

## Extending the agent

### Add a new auto-fix rule
Add a detection block to `validate_node` in `agent/review_engine.py`. Pattern:
```python
pattern = re.compile(r'your_pattern', re.MULTILINE)
for m in pattern.finditer(content):
    line_no = content[:m.start()].count("\n") + 1
    rid = f"CATEGORY_NAME_{line_no}"
    if rid not in existing_ids:
        existing_ids.add(rid)
        issues.append(DQRIssue(
            issue_id=rid,
            category=IssueCategory.BEST_PRACTICE,
            severity=IssueSeverity.TRIVIAL,
            line_number=line_no,
            description="What is wrong and why",
            original_code=m.group(0).strip(),
            suggested_fix="corrected version",
            requires_author_action=False,
        ))
```

### Add a new notification channel (Slack, email)
Add a `_send_slack()` method in `agent/notifier.py` and call it from `notify()`.

### Change severity thresholds
Adjust `AUTO_FIX_SEVERITY_THRESHOLD` in `.env`:
```
AUTO_FIX_SEVERITY_THRESHOLD=2   # 1=trivial only, 2=minor+trivial, 3=all except critical
```
