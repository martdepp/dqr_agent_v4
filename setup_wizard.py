"""
setup_wizard.py
---------------
First-run interactive setup wizard.

Runs before the FastAPI server starts if .env is missing or incomplete.
Asks the user for all required configuration values, validates them,
and writes a complete .env file.

On every subsequent run, this is skipped entirely.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ENV_FILE = Path(".env")

# Fields that must be present and non-empty for the app to start
REQUIRED_FIELDS = [
    "OPENAI_API_KEY",
    "WATCH_PATH",
    "TEMPLATE_FOLDER_PATH",
    "RECIPIENT_EMAIL",
]

# ---------------------------------------------------------------------------
# Colours for terminal output (Windows-safe via colorama fallback)
# ---------------------------------------------------------------------------
try:
    import colorama
    colorama.init()
    ORANGE = "\033[38;5;208m"
    CYAN   = "\033[96m"
    GREEN  = "\033[92m"
    RED    = "\033[91m"
    DIM    = "\033[2m"
    RESET  = "\033[0m"
    BOLD   = "\033[1m"
except ImportError:
    ORANGE = CYAN = GREEN = RED = DIM = RESET = BOLD = ""


def needs_setup() -> bool:
    """Return True if .env is missing or any required field is absent/empty."""
    if not ENV_FILE.exists():
        return True
    existing = _read_env_file()
    for field in REQUIRED_FIELDS:
        val = existing.get(field, "").strip()
        if not val or val.startswith("your_") or val == "changeme":
            return True
    return False


def run_wizard() -> None:
    """Run the interactive setup wizard and write .env."""
    _print_header()

    # Load any existing values as defaults
    existing = _read_env_file() if ENV_FILE.exists() else {}

    print(f"\n{CYAN}Answer each question below. Press Enter to keep the current value shown in brackets.{RESET}\n")

    config: dict[str, str] = {}

    # ------------------------------------------------------------------
    # 1. OpenAI API Key
    # ------------------------------------------------------------------
    _section("1 of 5 — API Key")
    print(f"{DIM}Your OpenAI-compatible API key (starts with sk- or gl-){RESET}")
    config["OPENAI_API_KEY"] = _ask(
        prompt="API Key",
        default=existing.get("OPENAI_API_KEY", ""),
        required=True,
        secret=True,
    )

    # ------------------------------------------------------------------
    # 2. API Base URL (optional)
    # ------------------------------------------------------------------
    _section("2 of 5 — API Base URL")
    print(f"{DIM}If you use a proxy/reseller (e.g. openrouter, groq), enter their base URL.")
    print(f"Leave blank if you use OpenAI directly.{RESET}")
    config["OPENAI_API_BASE"] = _ask(
        prompt="API Base URL",
        default=existing.get("OPENAI_API_BASE", ""),
        required=False,
        example="https://openrouter.ai/api/v1",
    )

    # ------------------------------------------------------------------
    # 3. Programme data folder
    # ------------------------------------------------------------------
    _section("3 of 5 — GRAD Root Folder")
    print(f"{DIM}The root folder of your GRAD programme data on the shared drive.")
    print(f"This is the folder the agent watches for new data.{RESET}")
    print(f"{DIM}Example: C:\\Users\\YourName\\SharedDrive\\ProgrammeData{RESET}")
    config["WATCH_PATH"] = _ask_path(
        prompt="GRAD root folder",
        default=existing.get("WATCH_PATH", ""),
        must_exist=True,
    )

    # ------------------------------------------------------------------
    # 4. Template folder
    # ------------------------------------------------------------------
    _section("4 of 5 — DQR Template Folder")
    print(f"{DIM}The folder containing your DQR .do file templates.")
    print(f"Should contain subfolders like 'Baseline & Endline Household Survey', 'Targeting', etc.{RESET}")
    print(f"{DIM}Example: C:\\Users\\YourName\\SharedDrive\\DQR Templates{RESET}")
    config["TEMPLATE_FOLDER_PATH"] = _ask_path(
        prompt="Template folder",
        default=existing.get("TEMPLATE_FOLDER_PATH", ""),
        must_exist=True,
    )

    # ------------------------------------------------------------------
    # 5. Recipient email
    # ------------------------------------------------------------------
    _section("5 of 5 — Report Email Address")
    print(f"{DIM}DQR completion reports will be emailed here when a job finishes.{RESET}")
    config["RECIPIENT_EMAIL"] = _ask(
        prompt="Your email address",
        default=existing.get("RECIPIENT_EMAIL", ""),
        required=True,
        validator=_validate_email,
    )

    # ------------------------------------------------------------------
    # Advanced defaults (not asked, but preserved if already set)
    # ------------------------------------------------------------------
    config["OPENAI_MODEL"]           = existing.get("OPENAI_MODEL", "gpt-4o")
    config["CHROMA_DB_PATH"]         = existing.get("CHROMA_DB_PATH", "./chroma_db")
    config["FILE_WATCHER_DEBOUNCE"]  = existing.get("FILE_WATCHER_DEBOUNCE", "3.0")
    config["API_HOST"]               = existing.get("API_HOST", "0.0.0.0")
    config["API_PORT"]               = existing.get("API_PORT", "8000")
    config["LOG_LEVEL"]              = existing.get("LOG_LEVEL", "INFO")
    config["AUTO_FIX_SEVERITY_THRESHOLD"] = existing.get("AUTO_FIX_SEVERITY_THRESHOLD", "2")

    # ------------------------------------------------------------------
    # Write .env
    # ------------------------------------------------------------------
    _write_env(config)

    print(f"\n{GREEN}{BOLD}✓ Configuration saved to .env{RESET}")
    print(f"{DIM}  You can edit it manually at any time, or re-run: python setup_wizard.py{RESET}\n")
    print(f"{ORANGE}Starting DQR Agent...{RESET}\n")


def force_rerun() -> None:
    """Entry point when user runs: python setup_wizard.py directly."""
    # Delete existing so needs_setup() returns True
    if ENV_FILE.exists():
        backup = Path(".env.backup")
        import shutil
        shutil.copy(ENV_FILE, backup)
        print(f"{DIM}Existing .env backed up to .env.backup{RESET}")
    run_wizard()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _print_header() -> None:
    print(f"\n{ORANGE}{'='*60}{RESET}")
    print(f"{ORANGE}{BOLD}  DQR AGENT SETUP{RESET}")
    print(f"{ORANGE}{'='*60}{RESET}")
    print(f"\n{CYAN}Welcome! This wizard will configure the agent for your machine.")
    print(f"Your settings will be saved in a local .env file.")
    print(f"This wizard only runs once — or when settings are missing.{RESET}")


def _section(title: str) -> None:
    print(f"\n{CYAN}{BOLD}  ── {title} ──{RESET}")


def _ask(
    prompt: str,
    default: str = "",
    required: bool = True,
    secret: bool = False,
    example: str = "",
    validator=None,
) -> str:
    display_default = ("*" * 8 + default[-4:]) if secret and default else default
    hint = f" [{display_default}]" if default else (f" (e.g. {example})" if example else "")
    if not required:
        hint += " (optional, press Enter to skip)"

    while True:
        try:
            if secret and default:
                raw = input(f"  {BOLD}{prompt}{RESET}{hint}: ").strip()
            else:
                raw = input(f"  {BOLD}{prompt}{RESET}{hint}: ").strip()
        except (KeyboardInterrupt, EOFError):
            print(f"\n{RED}Setup cancelled.{RESET}")
            sys.exit(0)

        value = raw if raw else default

        if required and not value:
            print(f"  {RED}This field is required.{RESET}")
            continue

        if validator and value:
            error = validator(value)
            if error:
                print(f"  {RED}{error}{RESET}")
                continue

        return value


def _ask_path(prompt: str, default: str = "", must_exist: bool = True) -> str:
    """Ask for a folder path with existence validation."""
    while True:
        raw = _ask(prompt=prompt, default=default, required=True)

        # Strip surrounding quotes (common when pasting from File Explorer)
        raw = raw.strip('"\'')

        path = Path(raw)
        if must_exist and not path.exists():
            print(f"  {RED}Folder not found: {raw}{RESET}")
            print(f"  {DIM}Make sure the shared drive is synced and the folder exists on your machine.{RESET}")
            cont = input(f"  Use this path anyway? (y/n): ").strip().lower()
            if cont == "y":
                return raw
            continue

        if must_exist and not path.is_dir():
            print(f"  {RED}That path exists but is not a folder.{RESET}")
            continue

        return raw


def _validate_email(value: str) -> str | None:
    """Basic email format check."""
    if "@" not in value or "." not in value.split("@")[-1]:
        return "That doesn't look like a valid email address."
    return None


def _read_env_file() -> dict[str, str]:
    """Parse existing .env file into a dict."""
    result = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, val = line.partition("=")
                result[key.strip()] = val.strip()
    except Exception:
        pass
    return result


def _write_env(config: dict[str, str]) -> None:
    """Write config dict to .env file."""
    lines = [
        "# DQR Agent — configuration",
        "# Generated by setup wizard. Edit manually or re-run: python setup_wizard.py",
        "",
        "# ── API ──────────────────────────────────────────────────────",
    ]
    for key in ["OPENAI_API_KEY", "OPENAI_API_BASE", "OPENAI_MODEL"]:
        if config.get(key):
            lines.append(f"{key}={config[key]}")

    lines += [
        "",
        "# ── Paths ────────────────────────────────────────────────────",
    ]
    for key in ["WATCH_PATH", "TEMPLATE_FOLDER_PATH"]:
        lines.append(f"{key}={config[key]}")

    lines += [
        "",
        "# ── Email ────────────────────────────────────────────────────",
        f"RECIPIENT_EMAIL={config['RECIPIENT_EMAIL']}",
        "",
        "# ── Advanced (safe to leave as defaults) ─────────────────────",
    ]
    for key in [
        "CHROMA_DB_PATH", "FILE_WATCHER_DEBOUNCE",
        "API_HOST", "API_PORT", "LOG_LEVEL",
        "AUTO_FIX_SEVERITY_THRESHOLD",
    ]:
        if config.get(key):
            lines.append(f"{key}={config[key]}")

    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Run directly: python setup_wizard.py
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    force_rerun()
