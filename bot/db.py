import logging
from datetime import datetime, timezone
from pathlib import Path

import asyncpg

logger = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


class Database:
    """Async PostgreSQL wrapper using an asyncpg connection pool."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        """Create the connection pool and initialize the database schema."""
        self._pool = await asyncpg.create_pool(dsn=self._dsn, min_size=1, max_size=10)
        await self.init_schema()
        logger.info("Database connection pool initialized.")

    async def close(self) -> None:
        """Close the connection pool."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
            logger.info("Database connection pool closed.")

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("Database pool is not initialized.")
        return self._pool

    async def init_schema(self) -> None:
        """Execute DDL statements from schema.sql."""
        ddl = SCHEMA_PATH.read_text(encoding="utf-8")
        async with self.pool.acquire() as conn:
            await conn.execute(ddl)

    async def save_message(
        self,
        chat_id: int,
        message_id: int,
        user_id: int,
        username: str | None,
        full_name: str,
        text: str,
        reply_to_message_id: int | None,
        created_at: datetime,
    ) -> None:
        """Insert a group text message, ignoring duplicates."""
        if created_at.tzinfo is None:
            created_at_utc = created_at.replace(tzinfo=timezone.utc)
        else:
            created_at_utc = created_at.astimezone(timezone.utc)

        query = """
            INSERT INTO messages (
                chat_id, message_id, user_id, username, full_name,
                text, reply_to_message_id, created_at
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            ON CONFLICT (chat_id, message_id) DO NOTHING
        """
        async with self.pool.acquire() as conn:
            await conn.execute(
                query,
                chat_id,
                message_id,
                user_id,
                username,
                full_name,
                text,
                reply_to_message_id,
                created_at_utc,
            )

    async def get_recent_messages(self, chat_id: int, limit: int) -> list[dict]:
        """Return the last `limit` messages of a chat in chronological order."""
        query = """
            SELECT chat_id, message_id, user_id, username, full_name,
                   text, reply_to_message_id, created_at
            FROM (
                SELECT chat_id, message_id, user_id, username, full_name,
                       text, reply_to_message_id, created_at
                FROM messages
                WHERE chat_id = $1
                ORDER BY created_at DESC, message_id DESC
                LIMIT $2
            ) AS recent
            ORDER BY created_at ASC, message_id ASC
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, chat_id, limit)
        return [dict(row) for row in rows]

    async def get_message(self, chat_id: int, message_id: int) -> dict | None:
        """Fetch a single message by (chat_id, message_id)."""
        query = """
            SELECT chat_id, message_id, user_id, username, full_name,
                   text, reply_to_message_id, created_at
            FROM messages
            WHERE chat_id = $1 AND message_id = $2
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(query, chat_id, message_id)
        return dict(row) if row is not None else None

    async def get_stats(self, chat_id: int) -> tuple[int, int]:
        """Return (total_messages, unique_users) for a chat."""
        query = """
            SELECT COUNT(*)::BIGINT AS total_messages,
                   COUNT(DISTINCT user_id)::BIGINT AS unique_users
            FROM messages
            WHERE chat_id = $1
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(query, chat_id)
        if row is None:
            return 0, 0
        return int(row["total_messages"]), int(row["unique_users"])

    async def delete_chat_messages(self, chat_id: int) -> int:
        """Delete all saved messages for a chat and return deleted row count."""
        query = "DELETE FROM messages WHERE chat_id = $1"
        async with self.pool.acquire() as conn:
            status = await conn.execute(query, chat_id)
        # asyncpg returns command tag like "DELETE 42"
        parts = status.split()
        if len(parts) == 2 and parts[1].isdigit():
            return int(parts[1])
        return 0
