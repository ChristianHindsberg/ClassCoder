"""Database engine and sessions: Postgres in production, SQLite for tests and local tries."""

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


NO_WRITE_LOCK = "classcoder_sqlite_no_write_lock"


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})
        _begin_immediate(engine)
        return engine
    return create_engine(url, pool_pre_ping=True)


def _begin_immediate(engine: Engine) -> None:
    """Postgres is the production database; SQLite is for tests and local tries.

    SQLite has no row locks, so SELECT ... FOR UPDATE locks nothing there. Instead every transaction
    starts with BEGIN IMMEDIATE, which takes the database's write lock at once, so two requests
    appending to the same workspace run one after the other. This is the SQLAlchemy recipe for
    pysqlite: turn off the driver's own transaction handling and emit BEGIN ourselves.
    """

    @event.listens_for(engine, "connect")
    def _no_driver_transactions(dbapi_connection, _record):
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(connection):
        # Tests read with a long-lived session of their own while the app handles requests. Such a
        # session (execution option NO_WRITE_LOCK) runs each statement on its own, so its reads
        # never hold the write lock the app is waiting for.
        if not connection.get_execution_options().get(NO_WRITE_LOCK):
            connection.exec_driver_sql("BEGIN IMMEDIATE")


_engine: Engine | None = None
_session_factory: sessionmaker | None = None


def configure(url: str | None = None) -> Engine:
    global _engine, _session_factory
    _engine = make_engine(url or get_settings().database_url)
    _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        configure()
    return _engine


def new_session() -> Session:
    if _session_factory is None:
        configure()
    return _session_factory()


def get_db() -> Iterator[Session]:
    db = new_session()
    try:
        yield db
    finally:
        db.close()
