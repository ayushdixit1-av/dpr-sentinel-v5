import os
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker, declarative_base

# Load local backend/.env if present (gitignored)
env_path = Path(__file__).resolve().parent.parent / ".env"
if env_path.exists():
    load_dotenv(env_path)

raw_url = (
    os.getenv("DATABASE_URL_POOLED")
    or os.getenv("DATABASE_URL")
    or "sqlite:///./dpr_sentinel_local.db"
)


def normalize_db_url(url: str) -> str:
    url = url.strip().strip('"').strip("'")
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://") and "+psycopg" not in url:
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = normalize_db_url(raw_url)

engine_kwargs = {
    "pool_pre_ping": True,
    "pool_recycle": 280,
}
if DATABASE_URL.startswith("sqlite"):
    engine_kwargs["connect_args"] = {"check_same_thread": False}
else:
    engine_kwargs["pool_size"] = 5
    engine_kwargs["max_overflow"] = 10

engine = create_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# Idempotent ALTER TABLE column registry so live Neon PostgreSQL never crashes with UndefinedColumn
MIGRATION_COLUMNS = {
    "projects": [
        ("irc_pack_version", "VARCHAR(64) DEFAULT 'IRC:SP:84-2019'"),
        ("state_code", "VARCHAR(16) DEFAULT 'GJ'"),
        ("sor_year", "INTEGER DEFAULT 2025"),
        ("circular_cutoff_date", "VARCHAR(32) DEFAULT '2025-03-31'"),
        ("terrain_class", "VARCHAR(32) DEFAULT 'plain_rolling'"),
        ("is_private", "BOOLEAN DEFAULT FALSE"),
        ("created_by_user_id", "INTEGER"),
        ("gate1_status", "VARCHAR(32) DEFAULT 'PENDING'"),
    ],
    "documents": [
        ("file_format", "VARCHAR(16) DEFAULT 'PDF'"),
        ("vector_text_pct", "DOUBLE PRECISION DEFAULT 100.0"),
        ("object_key", "VARCHAR(255)"),
    ],
    "findings": [
        ("fingerprint", "VARCHAR(64)"),
        ("evidence_hash", "VARCHAR(64)"),
        ("ai_tainted", "BOOLEAN DEFAULT FALSE"),
        ("severity", "VARCHAR(16) DEFAULT 'MAJOR'"),
        ("chainage_m", "DOUBLE PRECISION"),
        ("code_clause", "VARCHAR(160) DEFAULT ''"),
        ("suggested_action", "TEXT DEFAULT ''"),
        ("grouped_count", "INTEGER DEFAULT 1"),
        ("child_items_json", "JSON"),
        ("is_resolved", "BOOLEAN DEFAULT FALSE"),
    ],
    "boq_items": [
        ("work_category", "VARCHAR(64) DEFAULT 'GENERAL'"),
        ("formula_str", "VARCHAR(255)"),
        ("is_hardcoded_override", "BOOLEAN DEFAULT FALSE"),
        ("sor_band_status", "VARCHAR(64) DEFAULT 'NOT_CHECKED'"),
        ("mad_z_score", "DOUBLE PRECISION"),
        ("tfidf_dupe_of", "VARCHAR(64)"),
        ("finding_fingerprint", "VARCHAR(64)"),
    ],
    "audit_events": [
        ("finding_fingerprint", "VARCHAR(64)"),
        ("role", "VARCHAR(32) DEFAULT 'SYSTEM'"),
        ("prev_event_hash", "VARCHAR(64) DEFAULT 'GENESIS'"),
        ("event_hash", "VARCHAR(64) DEFAULT ''"),
    ],
    "users": [
        ("password_hash", "VARCHAR(255)"),
    ],
    "otp_tokens": [
        ("auth_mode", "VARCHAR(16) DEFAULT 'reset'"),
    ],
}


def run_idempotent_migrations(target_engine=None) -> None:
    """Create missing tables and idempotently add new v5.5 columns on Postgres & SQLite."""
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)

    inspector = inspect(eng)
    existing_tables = set(inspector.get_table_names())
    is_pg = eng.dialect.name == "postgresql"

    with eng.begin() as conn:
        for table_name, cols in MIGRATION_COLUMNS.items():
            if table_name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
            for col_name, col_ddl in cols:
                if col_name in existing_cols:
                    continue
                ddl = col_ddl if is_pg else col_ddl.replace("DOUBLE PRECISION", "REAL")
                if is_pg:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col_name} {ddl}"))
                else:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {ddl}"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
