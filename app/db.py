from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def make_engine(database_url: str):
    if database_url.startswith("sqlite:///") and ":memory:" not in database_url:
        raw_path = database_url.removeprefix("sqlite:///")
        # sqlite:////abs/path -> raw_path starts with /; sqlite:///./rel -> ./rel
        db_path = Path(raw_path)
        if str(db_path) not in ("", ":memory:"):
            db_path.parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    return create_engine(database_url, connect_args=connect_args, future=True)


def make_session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


# Columns added after 1.0.0; create_all never alters existing tables, so
# legacy databases (incl. the shipped demo DB) get them added in place.
_ADDED_COLUMNS = {
    "runs": {"snapshot_json": "JSON DEFAULT '{}'"},
    "results": {"expect_json": "JSON DEFAULT '{}'",
                "tags_json": "JSON DEFAULT '[]'",
                "case_note": "TEXT DEFAULT ''"},
}


def ensure_schema(engine) -> None:
    """create_all + additive column migration for pre-snapshot databases."""
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if table not in tables:
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(
                        f'ALTER TABLE "{table}" ADD COLUMN "{name}" {ddl}'))
