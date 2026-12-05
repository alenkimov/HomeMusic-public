"""The models and the migrations describe one schema: a table, a column or an index added on one side only fails here."""

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import URL, create_engine
from sqlalchemy.pool import NullPool

from app.db import get_database_url
from app.models.base import Base


def test_models_match_the_migrated_schema(postgres_template: URL):
    engine = create_engine(get_database_url(postgres_template), poolclass=NullPool)
    try:
        with engine.connect() as connection:
            diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    finally:
        engine.dispose()
    assert diff == []
