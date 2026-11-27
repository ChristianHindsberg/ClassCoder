"""Column types that differ between Postgres and SQLite."""

from sqlalchemy import JSON
from sqlalchemy.types import TypeDecorator

EMBEDDING_DIMENSIONS = 384


class Embedding(TypeDecorator):
    """A float vector: pgvector on Postgres, a JSON list elsewhere (tests on SQLite)."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(EMBEDDING_DIMENSIONS))
        return dialect.type_descriptor(JSON())

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return [float(x) for x in value]
