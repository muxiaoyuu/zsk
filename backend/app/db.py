# Provides SQLite connections and per-operation SQLAlchemy sessions.

from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .settings import Settings


class Database:
    """Own the database connection pool for one API or worker process."""

    def __init__(self, settings: Settings) -> None:
        self.engine = create_async_engine(settings.database_url(asynchronous=True))

        @event.listens_for(self.engine.sync_engine, "connect")
        def configure_sqlite(connection, _) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def close(self) -> None:
        """Release SQLite connections when the process exits."""
        await self.engine.dispose()
