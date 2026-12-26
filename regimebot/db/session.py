"""Engine and session helpers, plus running migrations."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection, Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def make_engine(url: str, read_only: bool = False) -> Engine:
    """Create an engine. For SQLite: create the file's directory, enforce FKs, use WAL.

    ``read_only``: every write through the engine fails in the database, a missing SQLite file is
    an error instead of being created, and the reads of one session see one state of the data.
    """
    parsed = make_url(url)
    is_sqlite = parsed.get_backend_name() == "sqlite"
    if read_only:
        return _read_only_engine(parsed, is_sqlite)
    if is_sqlite and parsed.database not in (None, "", ":memory:"):
        Path(str(parsed.database)).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url)
    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn: Any, _record: object) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    return engine


def _read_only_engine(url: URL, is_sqlite: bool) -> Engine:
    if not is_sqlite:
        options = {"postgresql_readonly": True, "isolation_level": "REPEATABLE READ"}
        return create_engine(url, execution_options=options)
    existing = {"mode": "rw", "uri": "true"}
    engine = create_engine(url.set(database=f"file:{quote(str(url.database))}", query=existing))

    @event.listens_for(engine, "connect")
    def _refuse_writes(dbapi_conn: Any, _record: object) -> None:
        dbapi_conn.isolation_level = None
        dbapi_conn.execute("PRAGMA query_only=ON")

    @event.listens_for(engine, "begin")
    def _read_one_state(conn: Connection) -> None:
        conn.exec_driver_sql("BEGIN")

    return engine


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """Session that commits on success, rolls back on error and always closes."""
    with Session(engine) as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


def upgrade_to_head(url: str) -> None:
    """Run Alembic migrations up to head against ``url``."""
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # ini interpolation
    command.upgrade(cfg, "head")
