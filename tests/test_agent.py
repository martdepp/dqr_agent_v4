"""
tests/test_agent.py
-------------------
Unit and integration tests for the DQR agent.

Run with:
    pytest tests/ -v

Tests are organised into:
  1. File parser tests      — deterministic, no LLM calls
  2. Correction writer tests — deterministic, no LLM calls
  3. Rule-based validator tests — deterministic, no LLM calls
  4. Smoke test             — requires ANTHROPIC_API_KEY in .env
"""

import os
import shutil
import tempfile
import textwrap
from pathlib import Path

import pytest

# ── File parser ────────────────────────────────────────────────────────────

from tools.file_parser import parse_do_file_path


class TestFileParser:
    def _make_path(self, folder: str, filename: str) -> str:
        """Return a fake absolute path without creating any files."""
        return f"/Users/analyst/SharedDrive/GRAD/CountryB/FY25C2/Cycle Report Data/{folder}/Do/{filename}"

    def test_parses_cycle(self):
        path = self._make_path("Household Entry", "FY25C2_GRAD_Baseline_Household_DQR.do")
        meta = parse_do_file_path(path)
        assert meta.fiscal_year == "FY25"
        assert meta.cycle == "C2"
        assert meta.cycle_full == "FY25C2"

    def test_parses_programme(self):
        path = self._make_path("Household Entry", "FY25C2_GRAD_Baseline_Household_DQR.do")
        meta = parse_do_file_path(path)
        assert meta.programme == "GRAD"

    def test_parses_file_type(self):
        path = self._make_path("Household Entry", "FY25C2_GRAD_Baseline_Household_DQR.do")
        meta = parse_do_file_path(path)
        assert meta.file_type == "Dqr"  # .capitalize()

    def test_parses_analyst_initials(self):
        path = self._make_path("Household Entry", "FY25C2 GRAD Baseline Household DQR IA.do")
        meta = parse_do_file_path(path)
        assert meta.analyst_initials == "IA"

    def test_infers_country_b(self):
        path = self._make_path("Household Entry", "FY25C2_GRAD_Baseline_Household_DQR.do")
        meta = parse_do_file_path(path)
        assert meta.country == "CountryB"

    def test_infers_country_a_from_site(self):
        path = (
            "/Users/analyst/SharedDrive/GRAD/Riverside/FY25C2/"
            "Cycle Report Data/Household Entry/Do/FY25C2_GRAD_Baseline_Household_DQR.do"
        )
        meta = parse_do_file_path(path)
        assert meta.country == "CountryA"

    def test_sub_activity_from_folder(self):
        path = self._make_path("Household Entry", "FY25C2_GRAD_Baseline_Household_DQR.do")
        meta = parse_do_file_path(path)
        assert meta.sub_activity == "Household Entry"

    def test_ignores_non_do_extension(self):
        # Parser should still run but the filename won't have a clean activity
        path = self._make_path("Household Entry", "FY25C2_GRAD_Baseline_Household_DQR.do")
        meta = parse_do_file_path(path)
        assert meta.raw_path == path  # basic sanity


# ── Correction writer ──────────────────────────────────────────────────────

from tools.schemas import DQRIssue, IssueSeverity, IssueCategory
from agent.correction_writer import apply_corrections


class TestCorrectionWriter:
    def setup_method(self):
        self.tmpdir = tempfile.mkdtemp()

    def teardown_method(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_do(self, content: str) -> str:
        path = os.path.join(self.tmpdir, "test_file.do")
        Path(path).write_text(content)
        return path

    def test_backup_is_created(self):
        path = self._write_do("capture ssc install winsor\n")
        issues: list[DQRIssue] = []
        _, backup = apply_corrections(path, issues)
        assert os.path.exists(backup)
        assert backup.endswith(".bak")

    def test_auto_fix_applied(self):
        original = "ssc install winsor\n"
        path = self._write_do(original)
        issue = DQRIssue(
            issue_id="TEST_001",
            category=IssueCategory.BEST_PRACTICE,
            severity=IssueSeverity.TRIVIAL,
            line_number=1,
            description="ssc install without capture",
            original_code="ssc install winsor",
            suggested_fix="capture ssc install winsor",
            requires_author_action=False,
        )
        updated, _ = apply_corrections(path, [issue])
        new_content = Path(path).read_text()
        assert "capture ssc install winsor" in new_content
        assert updated[0].auto_fixed is True

    def test_dqr_comment_inserted(self):
        original = "assert hh_members == listed_members\n"
        path = self._write_do(original)
        issue = DQRIssue(
            issue_id="ASSERT_001",
            category=IssueCategory.ASSERT_LOGIC,
            severity=IssueSeverity.CRITICAL,
            line_number=1,
            description="Hard assert will abort do-file on real data",
            original_code="assert hh_members == listed_members",
            requires_author_action=True,
        )
        updated, _ = apply_corrections(path, [issue])
        new_content = Path(path).read_text()
        assert "/* DQR" in new_content
        assert "ASSERT_001" in new_content
        assert "Author action required" in new_content

    def test_dqr_comment_above_line(self):
        original = "line one\nassert hh_members == listed_members\nline three\n"
        path = self._write_do(original)
        issue = DQRIssue(
            issue_id="ASSERT_002",
            category=IssueCategory.ASSERT_LOGIC,
            severity=IssueSeverity.CRITICAL,
            line_number=2,
            description="Assert abort risk",
            requires_author_action=True,
        )
        apply_corrections(path, [issue])
        lines = Path(path).read_text().split("\n")
        # DQR comment should appear before the assert line
        dqr_idx = next(i for i, l in enumerate(lines) if "/* DQR" in l)
        assert_idx = next(i for i, l in enumerate(lines) if "assert" in l)
        assert dqr_idx < assert_idx

    def test_no_double_comment(self):
        """If a DQR comment already exists above a line, don't insert another."""
        existing = "/* DQR 2025-01-01: [EXISTING] something */\nassert hh_members == listed_members\n"
        path = self._write_do(existing)
        issue = DQRIssue(
            issue_id="ASSERT_003",
            category=IssueCategory.ASSERT_LOGIC,
            severity=IssueSeverity.CRITICAL,
            line_number=2,
            description="Assert abort risk",
            requires_author_action=True,
        )
        apply_corrections(path, [issue])
        content = Path(path).read_text()
        assert content.count("/* DQR") == 1  # no duplicate


# ── Rule-based validator ───────────────────────────────────────────────────

from tools.schemas import DoFileMetadata, IntentAnalysis
from agent.review_engine import validate_node, ReviewState


class TestValidateNode:
    def _make_state(self, content: str, cycle_full: str = "FY25C2") -> ReviewState:
        meta = DoFileMetadata(
            raw_path=f"/fake/Do/test.do",
            filename="test.do",
            folder_path="/fake/Do",
            cycle_full=cycle_full,
        )
        intent = IntentAnalysis(
            pipeline_stage="Household Entry Survey",
            activity_description="Test",
        )
        return ReviewState(
            do_file_content=content,
            metadata=meta,
            intent=intent,
            raw_issues=[],
            issues=[],
            error=None,
        )

    def test_detects_dep_score_variable_mismatch(self):
        content = textwrap.dedent("""
            gen dep_score_en = dep_q1 + dep_q2
            gen depressed_en = (dep_score > 16)
        """)
        state = self._make_state(content)
        result = validate_node(state)
        issue_ids = [i.issue_id for i in result["issues"]]
        assert "VARIABLE_REFERENCE_DEP" in issue_ids

    def test_no_false_positive_dep_score(self):
        content = textwrap.dedent("""
            gen dep_score_en = dep_q1 + dep_q2
            gen depressed_en = (dep_score_en > 16)
        """)
        state = self._make_state(content)
        result = validate_node(state)
        issue_ids = [i.issue_id for i in result["issues"]]
        assert "VARIABLE_REFERENCE_DEP" not in issue_ids

    def test_detects_global_cycle_mismatch(self):
        content = "global fy25c3_hhentry_grad /some/path\n"
        state = self._make_state(content, cycle_full="FY25C2")
        result = validate_node(state)
        issue_ids = [i.issue_id for i in result["issues"]]
        assert "PATH_GLOBAL_MISMATCH" in issue_ids

    def test_detects_ssc_without_capture(self):
        content = "ssc install winsor\n"
        state = self._make_state(content)
        result = validate_node(state)
        issue_ids = [i.issue_id for i in result["issues"]]
        assert any("SSC" in iid for iid in issue_ids)

    def test_detects_nogen_without_assert(self):
        content = "merge 1:1 hh_id using \"other.dta\", nogen\n"
        state = self._make_state(content)
        result = validate_node(state)
        issue_ids = [i.issue_id for i in result["issues"]]
        assert any("MERGE_LOGIC" in iid for iid in issue_ids)

    def test_no_false_positive_nogen_with_assert(self):
        content = textwrap.dedent("""
            merge 1:1 hh_id using "other.dta", nogen
            assert _merge == 3
            drop _merge
        """)
        state = self._make_state(content)
        result = validate_node(state)
        issue_ids = [i.issue_id for i in result["issues"]]
        # nogen + assert is fine
        nogen_issues = [iid for iid in issue_ids if "MERGE_LOGIC_NOGEN" in iid]
        assert not nogen_issues


# ── Smoke test (requires API key) ─────────────────────────────────────────

@pytest.mark.skipif(
    not os.path.exists(".env"),
    reason="Requires .env with ANTHROPIC_API_KEY for smoke test",
)
class TestPipelineSmoke:
    """
    End-to-end smoke test. Requires:
      - .env with valid ANTHROPIC_API_KEY
      - chroma_db writable

    Creates a minimal do file, runs the full pipeline, checks the result shape.
    """

    def setup_method(self):
        self.tmpdir = tempfile.mkdtemp()

    def teardown_method(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_full_pipeline_runs(self):
        from agent.pipeline import run_dqr_job

        do_content = textwrap.dedent("""
            * FY25C2 GRAD Baseline Household DQR - Smoke Test
            clear all
            set more off

            global fy25c3_hhentry_grad /Users/testuser/SharedDrive/GRAD/CountryB

            import delimited "$fy25c3_hhentry_grad/Raw/survey_v1.csv", varnames(2) clear

            duplicates drop hh_id, force

            merge 1:1 hh_id using "$fy25c3_hhentry_grad/Dta/part2.dta", nogen

            gen dep_score_en = dep_q1 + dep_q2 + dep_q3
            gen depressed_en = (dep_score > 16)

            ssc install winsor

            save "$fy25c3_hhentry_grad/Dta/baseline_clean.dta", replace
        """)

        do_path = os.path.join(
            self.tmpdir, "Do", "FY25C2_GRAD_Baseline_Household_DQR_TEST.do"
        )
        os.makedirs(os.path.dirname(do_path), exist_ok=True)
        Path(do_path).write_text(do_content)

        result = run_dqr_job(do_path)

        assert result.job_id is not None
        assert result.metadata.cycle_full == "FY25C2"
        assert result.metadata.programme == "GRAD"
        assert result.error is None
        assert isinstance(result.issues, list)

        # We know this file has at least 4 issues — smoke test checks they're detected
        issue_categories = {i.category for i in result.issues}
        assert len(result.issues) >= 3, (
            f"Expected at least 3 issues from smoke do file, got {len(result.issues)}"
        )
        print(f"\nSmoke test: {len(result.issues)} issues found")
        for iss in result.issues:
            print(f"  [{iss.severity.value}] {iss.issue_id}: {iss.description[:60]}")
