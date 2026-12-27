# Runs Alembic against the SQLite file configured for the API and worker.

from alembic import context
from sqlalchemy import create_engine

from app.models import Base
from app.settings import get_settings


def run_migrations() -> None:
    """Configure Alembic for SQL export or apply revisions to the configured database."""
    settings = get_settings()
    if context.is_offline_mode():
        context.configure(url=settings.database_url(), target_metadata=Base.metadata, literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
        return

    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(settings.database_url())
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
            context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
