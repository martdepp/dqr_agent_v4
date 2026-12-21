"""
rag/knowledge_base.py
---------------------
RAG knowledge base for the DQR agent.

Two layers:
1. HARD-CODED DOMAIN KNOWLEDGE — programme facts, Stata best
   practices, common DQR patterns. Always present, no documents needed.
2. USER-PROVIDED DOCUMENTS — seeded at runtime from files the user drops
   into the knowledge base.

Uses ChromaDB as the vector store. Embeddings are computed via
langchain-community's HuggingFace embeddings (no extra API cost) or
can be swapped to Anthropic embeddings.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import chromadb
from chromadb.config import Settings as ChromaSettings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_chroma import Chroma
from langchain_openai import OpenAIEmbeddings

from config import get_logger, settings

logger = get_logger(__name__)

# Thresholds come from settings so each programme can set its own rules.
_TAIL = settings.winsor_tail
_ABSENCE = settings.member_absence_months
_AGE = f"{settings.participant_min_age}–{settings.participant_max_age}"
_GROUP = f"{settings.group_min_size}–{settings.group_max_size}"

# ---------------------------------------------------------------------------
# Hard-coded programme domain knowledge
# Each entry is a dict: {"id": str, "content": str, "metadata": dict}
# ---------------------------------------------------------------------------

DOMAIN_KNOWLEDGE: list[dict] = [
    # --- Programme context ---
    {
        "id": "prog_programme_overview",
        "content": (
            "The programme is a multi-country poverty graduation programme "
            "(the sites and country names in this repository are illustrative). "
            "Cohort naming convention: FY[YY]C[N], e.g. FY24C1 = Fiscal Year 2024 Cycle 1. "
            "The data pipeline in order is: Targeting (PPI) → BO Registration → "
            "BSG Registration → Businesses (SB Application, PR Application, Spot Checks) "
            "→ Entry/Exit Surveys (Household Entry/Exit, C&E) → EOC Stats."
        ),
        "metadata": {"category": "programme", "source": "system"},
    },
    {
        "id": "prog_folder_structure",
        "content": (
            "Standard folder structure for all programme activities: "
            "[Activity]/Do/ — .do files the agent reviews. "
            "[Activity]/Raw/ — CSV inputs from the CRM or KoBoToolbox. "
            "[Activity]/Dta/ — Stata .dta datasets. "
            "[Activity]/Reports/ — CSV outputs for follow-up. "
            "[Activity]/DQR Notes/ — manual review comments. "
            "[Activity]/Clean TW Dataset/ — final cleaned dataset for field teams. "
            "Do files should use relative paths via globals set from c(username), "
            "NOT hardcoded absolute paths. Hardcoded paths break on other machines."
        ),
        "metadata": {"category": "programme", "source": "system"},
    },

    # --- Data sources ---
    {
        "id": "prog_data_sources",
        "content": (
            "programme data sources: "
            "1. CRM reports exported as CSV — used for registration data (BO, BSG). "
            "2. KoBoToolbox surveys exported as CSV — multiple versions (v1, v2, v3) exist. "
            "   Always check the do file is reading the latest CSV version. "
            "   CSV imports use varnames(2) because row 1 is the label row in KoBoToolbox exports. "
            "3. Merged .dta files in the Dta/ folder are intermediate datasets. "
            "Survey types include: Household Entry Survey Pt 1 (consumption, assets, roster), "
            "Household Entry Survey Pt 2 (income, depression screening), "
            "Household Exit Survey, C&E (cost-effectiveness) survey."
        ),
        "metadata": {"category": "data_sources", "source": "system"},
    },

    # --- Common DQR issues ---
    {
        "id": "dqr_issue_duplicates",
        "content": (
            "DQR ISSUE — Duplicates: "
            "In programme surveys, hh_id is the primary household identifier. "
            "In Household Entry surveys, each household has TWO records (Part 1 and Part 2). "
            "Duplicates with hh_count==2 are expected; hh_count==4 indicates true duplicates. "
            "Correct pattern: run 'duplicates report hh_id' FIRST to document, then "
            "'duplicates tag hh_id, gen(dup)' and inspect before any drop. "
            "NEVER use 'duplicates drop hh_id, force' without a prior report and list. "
            "After dropping, assert the expected N remains."
        ),
        "metadata": {"category": "dqr_issue", "issue": "duplicates", "source": "system"},
    },
    {
        "id": "dqr_issue_incomplete_records",
        "content": (
            "DQR ISSUE — Incomplete Records: "
            "An incomplete record is a household with Part 1 data but no Part 2 (or vice versa). "
            "After separating survey types, merge Part 1 and Part 2 on hh_id using merge 1:1. "
            "Assert _merge==3 before dropping _merge — any _merge==1 or _merge==2 is an "
            "incomplete record requiring investigation. "
            "List the affected households: list hh_id hh_name bm_cycle if _merge!=3. "
            "Never use nogen on a merge intended to check completeness."
        ),
        "metadata": {"category": "dqr_issue", "issue": "incomplete_records", "source": "system"},
    },
    {
        "id": "dqr_issue_missing_data",
        "content": (
            "DQR ISSUE — Missing Data: "
            "Key variables to check for missing: hh_id, hh_name, bm_cycle, mobileuser, "
            "hh_members, startdate, enddate, survey_type. "
            "Use 'ta var, mi' or 'codebook var' to detect missingness. "
            "For numeric variables, check for sentinel values used as proxies for missing: "
            "99, 999, 98, 97, -9, -99. These must be replaced with . (Stata missing). "
            "Consumption variables (amount_, quantity_, ucost_) should never be missing "
            "when the corresponding expenditure_ or consumption_ indicator is 'Yes'."
        ),
        "metadata": {"category": "dqr_issue", "issue": "missing_data", "source": "system"},
    },
    {
        "id": "dqr_issue_wrong_entries",
        "content": (
            "DQR ISSUE — Wrong Entries: "
            "Common wrong entry patterns in programme: "
            "1. Data entry errors in amounts — e.g. 15000 entered instead of 1500 (extra zero). "
            "2. Wrong unit selection in KoBoToolbox — e.g. 'Pack' instead of 'Heap' for onions. "
            "3. Name misspellings in text fields — use strproper/stritrim/trim to standardise. "
            "4. Amounts entered under 'Yes' expenditure but value is 0 or near-zero (below a plausible minimum in local currency). "
            "5. Outlier asset values — total reported > plausible unit price × quantity. "
            "6. Hardcoded hh_id corrections (replace var = X if hh_id==12345) are fragile — "
            "   flag these for the analyst to verify against the latest data pull."
        ),
        "metadata": {"category": "dqr_issue", "issue": "wrong_entries", "source": "system"},
    },

    # --- Merge best practices ---
    {
        "id": "stata_merge_best_practices",
        "content": (
            "Stata merge best practices for programme do files: "
            "1. Always run 'duplicates report [key]' on BOTH datasets before merging. "
            "2. State the correct merge type: 1:1 for unique keys both sides; "
            "   m:1 when the using dataset has one record per key; "
            "   1:m when the master dataset has one record per key. "
            "3. NEVER use nogen immediately without first inspecting _merge. "
            "   Correct pattern: merge ..., then 'assert _merge==3' or 'li if _merge!=3', "
            "   then 'drop _merge'. "
            "4. Using nogen suppresses the _merge variable — only acceptable if a "
            "   prior comment documents why all matches are guaranteed. "
            "5. After merge, check obs count vs expectation."
        ),
        "metadata": {"category": "best_practice", "topic": "merge", "source": "system"},
    },

    # --- Path conventions ---
    {
        "id": "stata_path_conventions",
        "content": (
            "programme do file path conventions: "
            "Globals should be defined using c(username) to build the path dynamically. "
            "Pattern: local user = c(username); global root /Users/`user'/SharedDrive/... "
            "Then optionally override for specific users with: if c(username)==\"name\" { ... } "
            "All file references must use $global_name/subfolder/file.dta. "
            "Hardcoded absolute paths like /Users/someanalyst/Documents/... break on any "
            "other machine and must be replaced with the global pattern. "
            "The global name must match the cycle: fy25c2 not fy25c3."
        ),
        "metadata": {"category": "best_practice", "topic": "paths", "source": "system"},
    },

    # --- Variable labelling ---
    {
        "id": "stata_variable_labels",
        "content": (
            "Stata variable labelling best practice: "
            "Every variable created with gen, egen, or rename should have a 'label variable' "
            "command immediately after. "
            "Format: label variable varname \"Human readable description\" "
            "Key variables to always label: hh_members, listed_members, time_diff, "
            "consumption aggregates (fbconsumption, reconsumption, inconsumption, consumption), "
            "winsorised versions (win_*), depression score variables (dep_score_en, depressed_en), "
            "flag variables, count variables (count_existence, listed_hh_members). "
            "Value labels should also be defined for binary or categorical generated variables."
        ),
        "metadata": {"category": "best_practice", "topic": "labels", "source": "system"},
    },

    # --- Consumption aggregate construction ---
    {
        "id": "consumption_aggregate_construction",
        "content": (
            "programme consumption aggregate construction: "
            "Three components are combined into total household per-capita consumption: "
            "1. Food & Beverage (fbconsumption): weekly household food expenditure × 52 ÷ hh_members. "
            "   Computed from reshaped long food basket. Price imputation: own price if available, "
            "   else regional median price by country × product × unit. "
            "2. Recurring expenditure (reconsumption): monthly recurring expenses × 12 ÷ hh_members. "
            "3. Infrequent expenditure (inconsumption): annual infrequent expenses ÷ hh_members. "
            "Final: consumption = fbconsumption + reconsumption + inconsumption (rowtotal). "
            "Each component dataset must be cleaned separately before merging on hh_id. "
            "All three must have the same set of hh_ids — assert _merge==3 on each merge. "
            f"Winsorisation: winsor at p({_TAIL}) both tails after combining (configurable). "
            "CRITICAL: hh_members used in the denominator must be the CORRECTED count "
            f"(after reconciling listed vs stated members and removing absentees >{_ABSENCE} months)."
        ),
        "metadata": {"category": "domain_knowledge", "topic": "consumption", "source": "system"},
    },

    # --- Depression scoring ---
    {
        "id": "cesd_depression_scoring",
        "content": (
            "Depression screening uses the CES-D 20-item scale. "
            "Negative items (dep_q1,2,3,5,6,7,9,10,11,13,14,15,17,18,19,20): "
            "  Rarely/none=0, Some/little=1, Occasionally/moderate=2, Most/all=3. "
            "Positive items (dep_q4, dep_q8, dep_q12, dep_q16): reverse scored: "
            "  Rarely/none=3, Some/little=2, Occasionally/moderate=1, Most/all=0. "
            "Total score = sum of all 20 items (0–60). "
            "Cutoff: score > 16 indicates probable depression. "
            "Variable naming: dep_score_en (entry), dep_score_ex (exit). "
            "The depressed indicator uses the SAME suffix: depressed_en, not depressed. "
            "CRITICAL: the cutoff condition must be dep_score_en > 16, not dep_score > 16 — "
            "referencing the wrong variable name will silently produce all-missing results."
        ),
        "metadata": {"category": "domain_knowledge", "topic": "depression_screening", "source": "system"},
    },

    # --- Asset index ---
    {
        "id": "asset_index_construction",
        "content": (
            "programme asset index: assets are reshaped from wide to long using hh_id as panel id. "
            "Two variables per asset: number_ (count of items) and amount_ (unit value). "
            "Total asset value per asset line: amount_assets = number_ × amount_. "
            "Where amount_ is missing, replace with median value for that asset in that country. "
            "Sentinel value 99 is used as unknown/missing unit price — replace with median before calc. "
            "Final: collapse(sum) amount_assets by hh_id for total household asset value. "
            f"Winsorise at p({_TAIL}). "
            "Common errors: confusing total reported value (all units) vs unit price; "
            "failing to divide by number when a household enters the total value for multiple items."
        ),
        "metadata": {"category": "domain_knowledge", "topic": "assets", "source": "system"},
    },

    # --- Household member reconciliation ---
    {
        "id": "hh_member_reconciliation",
        "content": (
            "programme household member count reconciliation process: "
            "KoBoToolbox collects hh_members (stated by respondent) and a roster of names. "
            "Enumerators sometimes re-list the respondent in the member roster — creating double-count. "
            "Steps: 1. Count listed respondents. 2. Count listed members. "
            "3. Check if respondent name appears in member list (dupulicate_respondent flag). "
            "4. Compute listed_members = listed_respondents + listed_hh_members - duplicates. "
            "5. Flag where listed_members != hh_members. "
            "6. Replace hh_members with listed_members after investigation. "
            f"7. Subtract members away >{_ABSENCE} months from corrected hh_members. "
            "8. Final hh_members used in all per-capita calculations. "
            "NOTE: assert hh_members == listed_members will ABORT the do-file if any discrepancy "
            "exists — this should be replaced with a count and list, not a hard assert."
        ),
        "metadata": {"category": "domain_knowledge", "topic": "hh_roster", "source": "system"},
    },
    {
    "id": "bo_registration_structure",
    "content": (
        "programme BO Registration data structure: "
        "Source is a CRM CSV report exported as 'BO Registration DQR.csv' or similar. "
        "Key identifier: bo_id (CRM record ID) or national_id. "
        "Key variables: bo_name, bo_gender, bo_dob, bo_age, national_id, "
        "phone_number, village, sub_county, district, bsg_name, bsg_id, "
        "training_status, registration_date, mobileuser, enumerator_name. "
        "Common issues: duplicate bo_id due to re-registration; "
        "phone numbers with leading zeros dropped by Excel; "
        "national_id format inconsistencies (spaces, dashes); "
        "age calculated incorrectly from dob (use age at registration date); "
        "missing bsg_id when BO not yet assigned to a group; "
        "name misspellings — use strproper() and strtrim() to standardise. "
        "After dedup on bo_id, assert no duplicates on national_id within same cycle."
    ),
    "metadata": {"category": "domain_knowledge", "topic": "bo_registration", "source": "system"},
},
{
    "id": "bo_registration_dqr_checks",
    "content": (
        "BO Registration DQR checklist: "
        "1. Import CRM CSV with varnames(1) — CRM exports have headers in row 1. "
        "2. duplicates report bo_id — flag any count > 1. "
        "3. Check completeness: mdesc or codebook for all key variables. "
        "4. Validate bo_gender: only Male/Female/Other allowed — tabulate and flag others. "
        f"5. Validate bo_age: must be within the configured range ({_AGE}) — flag outside range. "
        "6. Validate phone_number: must be 10–13 digits — flag non-numeric or wrong length. "
        "7. Check national_id format consistency within country. "
        "8. Cross-check bo_name against national_id for potential mismatches. "
        "9. Verify bsg_id exists for all BOs marked as registered. "
        "10. Check registration_date within expected cycle date range. "
        "11. Flag BOs with same national_id registered in multiple cycles. "
        "12. Export clean list to Reports/ and CRM update list to CRM Updates/."
    ),
    "metadata": {"category": "dqr_checklist", "topic": "bo_registration", "source": "system"},
},
{
    "id": "crm_field_conventions",
    "content": (
        "CRM export conventions: exports usually use the API field name, not the label. "
        "Map API names to short analysis names once, at import "
        "(for example a custom Gender field to bo_gender, a cycle field to bm_cycle). "
        "CRM report exports have headers in ROW 1, so use varnames(1). "
        "KoBoToolbox exports have labels in row 1 and API names in row 2, so use varnames(2)."
    ),
    "metadata": {"category": "data_sources", "topic": "crm", "source": "system"},
},
{
    "id": "do_file_structure_conventions",
    "content": (
        "programme .do file structural conventions: "
        "Every do file must follow this section order: "
        "1. Header comment block: cycle, activity, analyst, date, purpose. "
        "2. Globals definition using c(username) for root path. "
        "3. Data import (import delimited or use). "
        "4. Initial deduplication: duplicates report then duplicates drop. "
        "5. Variable checks: codebook or mdesc for key variables. "
        "6. Data cleaning by module/section. "
        "7. Derived variables with label variable for each. "
        "8. Final checks: assert statements, count, summarise. "
        "9. Export to Reports/ and CRM Updates/. "
        "10. Save clean dataset to Dta/. "
        "The globals block must define: $raw $dta $reports $sfupdate. "
        "All file references must use these globals — never hardcode absolute paths."
    ),
    "metadata": {"category": "best_practice", "topic": "do_file_structure", "source": "system"},
},
{
    "id": "bsg_registration_structure",
    "content": (
        "programme BSG Registration data: "
        "BSG = Business Savings Group. Each BSG has: "
        f"bsg_id, bsg_name, group_size (configured target {_GROUP} members), "
        "village, sub_county, district, mobileuser, formation_date. "
        f"Common issues: group_size outside the configured {_GROUP} range; "
        "duplicate bsg_name within same village (likely same group, different spelling); "
        "BSGs with 0 registered BOs (formation started but not completed); "
        "mobileuser assigned to too many BSGs (data entry error). "
        "Key check: merge BSG registration with BO registration on bsg_id and "
        "verify group_size matches actual BO count."
    ),
    "metadata": {"category": "domain_knowledge", "topic": "bsg_registration", "source": "system"},
},
]

class DQRKnowledgeBase:
    """
    Vector store wrapper. Loads hard-coded domain knowledge on first init,
    and exposes query() for retrieval.
    """

    def __init__(self):
        import os
        # Ensure the base URL is set in the environment so the OpenAI
        # client picks it up regardless of which kwarg name the version uses
        if settings.openai_api_base:
            os.environ["OPENAI_API_BASE"] = settings.openai_api_base

        self._embeddings = OpenAIEmbeddings(
            model="text-embedding-3-small",
            openai_api_key=settings.openai_api_key,
            openai_api_base=settings.openai_api_base or None,
        )
        self._client = chromadb.PersistentClient(
            path=settings.chroma_db_path,
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self._vectorstore: Chroma | None = None
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        """Seed domain knowledge if not already present."""
        collection_names = [c.name for c in self._client.list_collections()]
        if settings.rag_collection_name not in collection_names:
            logger.info("Seeding knowledge base with %d domain knowledge entries", len(DOMAIN_KNOWLEDGE))
            self._seed_domain_knowledge()
        else:
            logger.info("Knowledge base already exists — loading collection")
            self._vectorstore = Chroma(
                client=self._client,
                collection_name=settings.rag_collection_name,
                embedding_function=self._embeddings,
            )

    def _seed_domain_knowledge(self) -> None:
        texts = [entry["content"] for entry in DOMAIN_KNOWLEDGE]
        metadatas = [entry["metadata"] for entry in DOMAIN_KNOWLEDGE]
        ids = [entry["id"] for entry in DOMAIN_KNOWLEDGE]

        self._vectorstore = Chroma(
            client=self._client,
            collection_name=settings.rag_collection_name,
            embedding_function=self._embeddings,
        )
        self._vectorstore.add_texts(texts=texts, metadatas=metadatas, ids=ids)
        logger.info("Knowledge base seeded successfully")

    def add_document(self, content: str, metadata: dict | None = None) -> str:
        """Add a user-provided document (e.g. uploaded DQR protocol doc)."""
        doc_id = "user_" + hashlib.md5(content.encode()).hexdigest()[:12]
        splitter = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=100)
        chunks = splitter.split_text(content)
        chunk_ids = [f"{doc_id}_{i}" for i in range(len(chunks))]
        chunk_meta = [{**(metadata or {}), "source": "user_document", "chunk": i}
                      for i in range(len(chunks))]
        self._vectorstore.add_texts(texts=chunks, metadatas=chunk_meta, ids=chunk_ids)
        logger.info("Added user document with %d chunks (id prefix: %s)", len(chunks), doc_id)
        return doc_id

    def query(self, query_text: str, k: int | None = None) -> list[dict]:
        """
        Retrieve the top-k most relevant knowledge chunks for a query.
        Returns a list of dicts with 'content' and 'metadata'.
        """
        k = k or settings.rag_top_k
        docs = self._vectorstore.similarity_search(query_text, k=k)
        return [{"content": doc.page_content, "metadata": doc.metadata} for doc in docs]

    def add_do_file(self, file_path: str, metadata: dict | None = None) -> str | None:
        """
        Ingest a .do file into the knowledge base.
        Returns doc_id if added, None if already present.
        """
        path_hash = "do_" + hashlib.md5(file_path.encode()).hexdigest()[:12]
        # Check if already indexed
        try:
            existing = self._vectorstore.get(ids=[path_hash])
            if existing and existing.get("ids"):
                logger.debug("do file already indexed: %s", file_path)
                return None
        except Exception:
            pass

        try:
            content = Path(file_path).read_text(encoding="utf-8", errors="replace")
            splitter = RecursiveCharacterTextSplitter(
                chunk_size=1000, chunk_overlap=150,
                separators=["\n\n", "\n*", "\n", " "]
            )
            chunks = splitter.split_text(content)
            chunk_ids = [f"{path_hash}_{i}" for i in range(len(chunks))]
            chunk_meta = [{
                **(metadata or {}),
                "source": "do_file",
                "file_path": file_path,
                "filename": Path(file_path).name,
                "chunk": i,
            } for i in range(len(chunks))]
            self._vectorstore.add_texts(texts=chunks, metadatas=chunk_meta, ids=chunk_ids)
            logger.info("Indexed do file: %s (%d chunks)", Path(file_path).name, len(chunks))
            return path_hash
        except Exception as exc:
            logger.warning("Failed to index do file %s: %s", file_path, exc)
            return None

    def add_csv_headers(self, file_path: str, metadata: dict | None = None) -> str | None:
        """
        Ingest only the headers + first data row of a CSV.
        Cheap way to teach the agent about variable names without loading full data.
        Returns doc_id if added, None if already present or failed.
        """
        import csv
        path_hash = "csv_" + hashlib.md5(file_path.encode()).hexdigest()[:12]
        try:
            existing = self._vectorstore.get(ids=[path_hash])
            if existing and existing.get("ids"):
                return None
        except Exception:
            pass

        try:
            p = Path(file_path)
            rows = []
            with open(p, encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.reader(f)
                for i, row in enumerate(reader):
                    if i >= 3:
                        break
                    rows.append(row[:100])  # cap at 100 columns

            if not rows:
                return None

            headers = rows[0]
            sample = rows[1] if len(rows) > 1 else []
            content = (
                f"CSV file: {p.name}\n"
                f"Column count: {len(headers)}\n"
                f"Headers: {', '.join(headers)}\n"
            )
            if sample:
                content += f"Sample values (row 1): {', '.join(str(v) for v in sample[:30])}"

            self._vectorstore.add_texts(
                texts=[content],
                metadatas=[{
                    **(metadata or {}),
                    "source": "csv_headers",
                    "file_path": file_path,
                    "filename": p.name,
                }],
                ids=[path_hash],
            )
            logger.info("Indexed CSV headers: %s (%d cols)", p.name, len(headers))
            return path_hash
        except Exception as exc:
            logger.warning("Failed to index CSV headers %s: %s", file_path, exc)
            return None

    def add_good_example(self, file_path: str, activity: str, cycle: str) -> str | None:
        """
        Add a do file that passed review with 0 critical issues as a 'good example'.
        These are weighted learning examples for the editor.
        """
        meta = {
            "source": "good_example",
            "activity": activity,
            "cycle": cycle,
            "file_path": file_path,
        }
        doc_id = self.add_do_file(file_path, metadata=meta)
        if doc_id:
            logger.info(
                "Good example added to KB: %s [%s %s]",
                Path(file_path).name, cycle, activity
            )
        return doc_id

    def is_indexed(self, file_path: str, prefix: str = "do") -> bool:
        """Check if a file is already in the knowledge base."""
        path_hash = f"{prefix}_" + hashlib.md5(file_path.encode()).hexdigest()[:12]
        try:
            existing = self._vectorstore.get(ids=[path_hash])
            return bool(existing and existing.get("ids"))
        except Exception:
            return False

    def add_do_file(self, file_path: str, metadata: dict | None = None) -> str | None:
        """Ingest a .do file into the knowledge base. Skips if already indexed."""
        path_hash = "do_" + hashlib.md5(file_path.encode()).hexdigest()[:12]
        try:
            existing = self._vectorstore.get(ids=[path_hash])
            if existing and existing.get("ids"):
                return None
        except Exception:
            pass
        try:
            file_content = Path(file_path).read_text(encoding="utf-8", errors="replace")
            splitter = RecursiveCharacterTextSplitter(
                chunk_size=1000, chunk_overlap=150,
                separators=["\n\n", "\n*", "\n", " "],
            )
            chunks = splitter.split_text(file_content)
            ids = [f"{path_hash}_{i}" for i in range(len(chunks))]
            metas = [{
                **(metadata or {}),
                "source": metadata.get("source", "do_file") if metadata else "do_file",
                "file_path": file_path,
                "filename": Path(file_path).name,
                "chunk": i,
            } for i in range(len(chunks))]
            self._vectorstore.add_texts(texts=chunks, metadatas=metas, ids=ids)
            logger.info("Indexed do file: %s (%d chunks)", Path(file_path).name, len(chunks))
            return path_hash
        except Exception as exc:
            logger.warning("Failed to index do file %s: %s", file_path, exc)
            return None

    def add_csv_headers(self, file_path: str, metadata: dict | None = None) -> str | None:
        """Ingest only headers + first data row of a CSV. Skips if already indexed."""
        path_hash = "csv_" + hashlib.md5(file_path.encode()).hexdigest()[:12]
        try:
            existing = self._vectorstore.get(ids=[path_hash])
            if existing and existing.get("ids"):
                return None
        except Exception:
            pass
        try:
            p = Path(file_path)
            rows = []
            with open(p, encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.reader(f)
                for i, row in enumerate(reader):
                    if i >= 3:
                        break
                    rows.append(row[:100])
            if not rows:
                return None
            headers = rows[0]
            sample  = rows[1] if len(rows) > 1 else []
            text = (
                f"CSV file: {p.name}\n"
                f"Columns ({len(headers)}): {', '.join(headers)}\n"
            )
            if sample:
                text += f"Sample row 1: {', '.join(str(v) for v in sample[:30])}"
            self._vectorstore.add_texts(
                texts=[text],
                metadatas=[{**(metadata or {}), "source": "csv_headers",
                            "file_path": file_path, "filename": p.name}],
                ids=[path_hash],
            )
            logger.info("Indexed CSV headers: %s (%d cols)", p.name, len(headers))
            return path_hash
        except Exception as exc:
            logger.warning("Failed to index CSV %s: %s", file_path, exc)
            return None

    def add_good_example(self, file_path: str, activity: str, cycle: str) -> str | None:
        """Add a do file that passed review with 0 critical issues as a good example."""
        doc_id = self.add_do_file(file_path, metadata={
            "source": "good_example",
            "activity": activity,
            "cycle": cycle,
        })
        if doc_id:
            logger.info("Good example added to KB: %s [%s %s]",
                        Path(file_path).name, cycle, activity)
        return doc_id

    def is_indexed(self, file_path: str, prefix: str = "do") -> bool:
        """Return True if this file path is already in the knowledge base."""
        path_hash = f"{prefix}_" + hashlib.md5(file_path.encode()).hexdigest()[:12]
        try:
            existing = self._vectorstore.get(ids=[path_hash])
            return bool(existing and existing.get("ids"))
        except Exception:
            return False



# Singleton — initialised once, shared across the application
_kb_instance: DQRKnowledgeBase | None = None


def get_knowledge_base() -> DQRKnowledgeBase:
    global _kb_instance
    if _kb_instance is None:
        _kb_instance = DQRKnowledgeBase()
    return _kb_instance
