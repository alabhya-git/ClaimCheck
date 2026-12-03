"""Runtime settings, read once from the environment.

Everything that changes between a laptop and the deployed service lives here.
Policy numbers (tolerances) are NOT here: they live in the `policy` table so a
reviewer can change them from the UI and press Re-evaluate.
"""
from __future__ import annotations

import os
from pathlib import Path

try:  # optional .env for local runs; never required
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SEED_DIR = DATA_DIR / "seed"
SAMPLES_DIR = DATA_DIR / "samples"


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{(DATA_DIR / 'claimcheck.db').as_posix()}"
    # Neon / Render hand out postgres:// or postgresql:// URLs; psycopg 3 needs the driver named.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _database_url()
IS_SQLITE = DATABASE_URL.startswith("sqlite")

# --- AI ---------------------------------------------------------------------
MODEL = os.environ.get("CLAIMCHECK_MODEL", "claude-opus-5-5")
READ_EFFORT = os.environ.get("CLAIMCHECK_READ_EFFORT", "medium")
AUX_EFFORT = os.environ.get("CLAIMCHECK_AUX_EFFORT", "low")  # line mapping + explanation
USE_FALLBACKS = os.environ.get("CLAIMCHECK_FALLBACKS", "1") not in ("0", "false", "no")
# Prices for cost accounting, USD per million tokens (claude-opus-5-5 list price).
PRICE_IN_PER_M = float(os.environ.get("CLAIMCHECK_PRICE_IN", "4.00"))
PRICE_OUT_PER_M = float(os.environ.get("CLAIMCHECK_PRICE_OUT", "20.00"))


def has_ai_credentials() -> bool:
    return bool(
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        or os.environ.get("ANTHROPIC_PROFILE")
    )


def reader_mode() -> str:
    """'claude' or 'local'. auto = claude when credentials are present."""
    mode = os.environ.get("CLAIMCHECK_READER", "auto").strip().lower()
    if mode in ("claude", "local"):
        return mode
    return "claude" if has_ai_credentials() else "local"


# --- Limits -----------------------------------------------------------------
MAX_UPLOAD_BYTES = int(float(os.environ.get("CLAIMCHECK_MAX_MB", "10")) * 1024 * 1024)
MAX_PAGES = int(os.environ.get("CLAIMCHECK_MAX_PAGES", "5"))
RUNS_PER_HOUR = int(os.environ.get("CLAIMCHECK_RUNS_PER_HOUR", "30"))
ADMIN_TOKEN = os.environ.get("CLAIMCHECK_ADMIN_TOKEN", "")
WORKERS = int(os.environ.get("CLAIMCHECK_WORKERS", "4"))

# The scenario calendar. Composer defaults and "today" in drafts use this so
# the demo reads the same on any day it is run.
TODAY_ISO = os.environ.get("CLAIMCHECK_TODAY", "2026-11-30")

POLICY_DEFAULTS = {
    "price_tolerance_pct": "2.0",
    "qty_tolerance_pct": "0",
    "cumulative_variance_cap": "250.00",
    "rounding_tolerance": "1.00",
    "line_tolerance": "0.01",
    "freight_max_amount": "150.00",
    "freight_max_pct": "3.0",
    "policy_version": "2026-11-29",
}
