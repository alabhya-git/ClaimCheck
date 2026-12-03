"""Database schema and connection helpers (SQLAlchemy Core).

PostgreSQL in Docker and production; SQLite when DATABASE_URL is unset so the
app starts with zero setup. The ledger commit takes row locks on Postgres
(SELECT ... FOR UPDATE) and a process lock on SQLite, so two invoices can never
claim the same open balance.
"""
from __future__ import annotations

import json
import threading
import warnings
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    exc as sa_exc,
    select,
)

from . import config

warnings.filterwarnings("ignore", category=sa_exc.SAWarning, message=".*Decimal.*")

meta = MetaData()
NUM = Numeric(16, 4)

state = Table(
    "state", meta,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)

policy = Table(
    "policy", meta,
    Column("key", String(64), primary_key=True),
    Column("value", String(64), nullable=False),
    Column("updated_at", DateTime),
    Column("updated_by", String(120)),
)

vendors = Table(
    "vendors", meta,
    Column("pk", Integer, primary_key=True, autoincrement=True),
    Column("epoch", Integer, nullable=False, index=True),
    Column("id", String(16), nullable=False),
    Column("name", String(200), nullable=False),
    Column("aliases", Text, default=""),
    Column("tax_id", String(40), default=""),
    Column("terms_days", Integer, nullable=False),
    Column("status", String(20), nullable=False),
    Column("email", String(200), default=""),
    Column("address", Text, default=""),
    Column("prefix", String(16), default=""),
    UniqueConstraint("epoch", "id"),
)

purchase_orders = Table(
    "purchase_orders", meta,
    Column("pk", Integer, primary_key=True, autoincrement=True),
    Column("epoch", Integer, nullable=False, index=True),
    Column("po_number", String(32), nullable=False),
    Column("vendor_id", String(16), nullable=False),
    Column("order_date", String(10), nullable=False),
    Column("currency", String(3), default="USD"),
    Column("buyer_name", String(120), default=""),
    Column("buyer_email", String(200), default=""),
    Column("status", String(16), default="open"),
    UniqueConstraint("epoch", "po_number"),
)

po_lines = Table(
    "po_lines", meta,
    Column("pk", Integer, primary_key=True, autoincrement=True),
    Column("epoch", Integer, nullable=False, index=True),
    Column("po_number", String(32), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_code", String(40), default=""),
    Column("description", Text, nullable=False),
    Column("uom", String(20), default="ea"),
    Column("qty_ordered", NUM, nullable=False),
    Column("unit_price", NUM, nullable=False),
    Column("match_policy", String(12), nullable=False, default="three_way"),
    UniqueConstraint("epoch", "po_number", "line_no"),
)

receipts = Table(
    "receipts", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("epoch", Integer, nullable=False, index=True),
    Column("po_number", String(32), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("qty_received", NUM, nullable=False),
    Column("received_date", String(10), nullable=False),
    Column("slip_ref", String(40), default=""),
    Column("source", String(12), default="seed"),
    Column("created_by", String(120), default=""),
    Column("created_at", DateTime),
)

invoices = Table(
    "invoices", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("epoch", Integer, nullable=False, index=True),
    Column("run_id", String(32), index=True),
    Column("source", String(12), nullable=False),  # history | run
    Column("vendor_id", String(16)),
    Column("vendor_name_raw", String(200), default=""),
    Column("number_raw", String(64), default=""),
    Column("number_norm", String(64), default="", index=True),
    Column("invoice_date", String(10)),
    Column("due_date", String(10)),
    Column("po_number", String(32)),
    Column("po_inferred", Boolean, default=False),
    Column("currency", String(3), default="USD"),
    Column("subtotal", NUM),
    Column("tax", NUM),
    Column("freight", NUM),
    Column("total", NUM),
    Column("file_sha256", String(64), index=True),
    Column("disposition", String(8)),
    # approved | paid | on_hold | released | returned | superseded
    Column("status", String(16), nullable=False),
    Column("confirmations", Text, default="{}"),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)

invoice_lines = Table(
    "invoice_lines", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("invoice_id", Integer, nullable=False, index=True),
    Column("line_index", Integer, nullable=False),
    Column("description", Text, default=""),
    Column("item_code", String(60), default=""),
    Column("qty", NUM),
    Column("unit_price", NUM),
    Column("amount", NUM),
    Column("po_line_no", Integer),
    Column("mapping_basis", String(80), default=""),
)

claims = Table(
    "claims", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("epoch", Integer, nullable=False, index=True),
    Column("invoice_id", Integer, nullable=False, index=True),
    Column("po_number", String(32), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("qty", NUM, nullable=False),
    Column("unit_price", NUM, nullable=False),
    Column("amount", NUM, nullable=False),
    Column("status", String(10), nullable=False),  # posted | pending | void
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)

holds = Table(
    "holds", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("epoch", Integer, nullable=False, index=True),
    Column("invoice_id", Integer, nullable=False, index=True),
    Column("run_id", String(32)),
    Column("code", String(32), nullable=False),
    Column("owner", String(16), nullable=False),
    Column("detail", Text, default=""),
    Column("release_when", Text, default=""),
    Column("amount_at_risk", NUM),
    # open | released | returned | reevaluated | superseded
    Column("status", String(16), nullable=False),
    Column("released_by", String(120)),
    Column("release_note", Text),
    Column("released_at", DateTime),
    Column("created_at", DateTime),
)

runs = Table(
    "runs", meta,
    Column("id", String(32), primary_key=True),
    Column("created_at", DateTime, nullable=False),
    Column("finished_at", DateTime),
    Column("source", String(16), nullable=False),  # upload | sample | compose | reevaluate | retry | eval | seed
    Column("sample_id", String(40)),
    Column("file_name", String(255), default=""),
    Column("file_sha256", String(64)),
    Column("status", String(12), nullable=False),  # queued | running | done | error
    Column("disposition", String(8)),
    Column("primary_code", String(32)),
    Column("headline", Text),
    Column("vendor_name", String(200)),
    Column("invoice_number", String(64)),
    Column("po_number", String(32)),
    Column("total", NUM),
    Column("read_type", String(10)),
    Column("reader", String(10)),
    Column("page_count", Integer),
    Column("duration_ms", Integer),
    Column("cost_usd", Numeric(10, 5)),
    Column("data_epoch", Integer, nullable=False),
    Column("decision", Text),
    Column("read_json", Text),
    Column("parent_run_id", String(32)),
    Column("superseded_by", String(32)),
    Column("invoice_id", Integer),
    Column("error", Text),
    Column("client", String(64)),
)

run_events = Table(
    "run_events", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(32), nullable=False, index=True),
    Column("seq", Integer, nullable=False),
    Column("stage", String(24), nullable=False),
    Column("phase", String(8), nullable=False),  # start | end
    Column("status", String(10), nullable=False),  # running | ok | warn | fail | skip | error
    Column("at", DateTime, nullable=False),
    Column("duration_ms", Numeric(12, 2)),
    Column("summary", Text, default=""),
    Column("detail", Text, default="{}"),
    UniqueConstraint("run_id", "seq"),
)

files = Table(
    "files", meta,
    Column("sha256", String(64), primary_key=True),
    Column("content", LargeBinary, nullable=False),
    Column("content_type", String(64), default="application/pdf"),
    Column("size", Integer),
    Column("page_count", Integer),
    Column("created_at", DateTime),
)

actions = Table(
    "actions", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", DateTime, nullable=False),
    Column("kind", String(20), nullable=False),
    Column("actor", String(120), default=""),
    Column("note", Text, default=""),
    Column("run_id", String(32)),
    Column("invoice_id", Integer),
    Column("epoch", Integer),
    Column("detail", Text, default="{}"),
)

eval_reports = Table(
    "eval_reports", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("created_at", DateTime, nullable=False),
    Column("pack", String(40)),
    Column("report", Text, nullable=False),
)


# --- engine -------------------------------------------------------------------

def _make_engine():
    if config.IS_SQLITE:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        eng = create_engine(
            config.DATABASE_URL,
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.execute("PRAGMA foreign_keys=OFF")
            cur.close()

        return eng
    return create_engine(config.DATABASE_URL, pool_pre_ping=True, pool_size=5, max_overflow=5, future=True)


engine = _make_engine()

# SQLite has no row locks; serialise ledger commits inside the process instead.
LEDGER_LOCK = threading.RLock()


def init_db() -> None:
    meta.create_all(engine)


@contextmanager
def tx():
    """A transaction. Commits on success, rolls back on error."""
    with engine.begin() as conn:
        yield conn


def connect():
    return engine.connect()


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_state(conn, key: str, default: str | None = None) -> str | None:
    row = conn.execute(select(state.c.value).where(state.c.key == key)).first()
    return row[0] if row else default


def set_state(conn, key: str, value: str) -> None:
    if conn.execute(select(state.c.key).where(state.c.key == key)).first():
        conn.execute(state.update().where(state.c.key == key).values(value=value))
    else:
        conn.execute(state.insert().values(key=key, value=value))


def current_epoch(conn) -> int:
    return int(get_state(conn, "epoch", "0") or 0)


class _Enc(json.JSONEncoder):
    def default(self, o):  # noqa: D401
        if isinstance(o, Decimal):
            # Keep money exact in JSON: strings, never floats.
            return format(o.normalize(), "f")
        if isinstance(o, datetime):
            return o.isoformat()
        if hasattr(o, "isoformat"):
            return o.isoformat()
        if hasattr(o, "model_dump"):
            return o.model_dump()
        return super().default(o)


def dumps(obj) -> str:
    return json.dumps(obj, cls=_Enc, ensure_ascii=False)


def loads(s: str | None, default=None):
    if not s:
        return default
    return json.loads(s)
