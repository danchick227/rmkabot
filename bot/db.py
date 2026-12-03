"""Async SQLAlchemy persistence for chat history and wiki vectors."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    DateTime,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    delete,
    distinct,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

if TYPE_CHECKING:
    from bot.wiki import WikiPage

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


class MessageRecord(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("chat_id", "message_id", name="uq_messages_chat_message"),
        Index("idx_messages_chat_created_at", "chat_id", text("created_at DESC")),
        Index("idx_messages_chat_user", "chat_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    username: Mapped[str | None] = mapped_column(Text)
    full_name: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WikiPageRecord(Base):
    __tablename__ = "wiki_pages"

    page_id: Mapped[str] = mapped_column(Text, primary_key=True)
    modified: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WikiChunkRecord(Base):
    __tablename__ = "wiki_chunks"
    __table_args__ = (
        UniqueConstraint("page_id", "chunk_idx"),
        Index(
            "idx_wiki_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    page_id: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    modified: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    chunk_idx: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(1024))


MESSAGE_FIELDS = (
    MessageRecord.chat_id,
    MessageRecord.message_id,
    MessageRecord.user_id,
    MessageRecord.username,
    MessageRecord.full_name,
    MessageRecord.text,
    MessageRecord.reply_to_message_id,
    MessageRecord.created_at,
)


class Database:
    """Async PostgreSQL access through SQLAlchemy sessions."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
        self._engine: AsyncEngine | None = None
        self._sessions = None

    async def connect(self) -> None:
        self._engine = create_async_engine(self._dsn, pool_size=10, max_overflow=0)
        self._sessions = async_sessionmaker(self._engine, expire_on_commit=False)
        try:
            await self.init_schema()
        except Exception:
            await self.close()
            raise
        logger.info("Database connection pool initialized.")

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._sessions = None
            logger.info("Database connection pool closed.")

    @property
    def sessions(self):
        if self._sessions is None:
            raise RuntimeError("Database pool is not initialized.")
        return self._sessions

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError("Database pool is not initialized.")
        return self._engine

    async def init_schema(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)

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
        created_at_utc = (
            created_at.replace(tzinfo=UTC)
            if created_at.tzinfo is None
            else created_at.astimezone(UTC)
        )
        statement = (
            insert(MessageRecord)
            .values(
                chat_id=chat_id,
                message_id=message_id,
                user_id=user_id,
                username=username,
                full_name=full_name,
                text=text,
                reply_to_message_id=reply_to_message_id,
                created_at=created_at_utc,
            )
            .on_conflict_do_nothing(constraint="uq_messages_chat_message")
        )
        async with self.sessions.begin() as session:
            await session.execute(statement)

    async def get_recent_messages(self, chat_id: int, limit: int) -> list[dict]:
        recent = (
            select(*MESSAGE_FIELDS)
            .where(MessageRecord.chat_id == chat_id)
            .order_by(MessageRecord.created_at.desc(), MessageRecord.message_id.desc())
            .limit(limit)
            .subquery()
        )
        statement = select(recent).order_by(recent.c.created_at, recent.c.message_id)
        async with self.sessions() as session:
            result = await session.execute(statement)
            return [dict(row) for row in result.mappings()]

    async def get_message(self, chat_id: int, message_id: int) -> dict | None:
        statement = select(*MESSAGE_FIELDS).where(
            MessageRecord.chat_id == chat_id,
            MessageRecord.message_id == message_id,
        )
        async with self.sessions() as session:
            row = (await session.execute(statement)).mappings().one_or_none()
            return dict(row) if row is not None else None

    async def get_stats(self, chat_id: int) -> tuple[int, int]:
        statement = select(
            func.count(), func.count(distinct(MessageRecord.user_id))
        ).where(
            MessageRecord.chat_id == chat_id,
        )
        async with self.sessions() as session:
            total, users = (await session.execute(statement)).one()
            return int(total), int(users)

    async def delete_chat_messages(self, chat_id: int) -> int:
        async with self.sessions.begin() as session:
            result = await session.execute(
                delete(MessageRecord).where(MessageRecord.chat_id == chat_id)
            )
            return cast(CursorResult, result).rowcount

    async def get_wiki_modified(self, page_id: str) -> datetime | None:
        async with self.sessions() as session:
            return await session.scalar(
                select(WikiPageRecord.modified).where(WikiPageRecord.page_id == page_id)
            )

    async def replace_wiki_page(
        self, page: WikiPage, vectors: list[list[float]], texts: list[str]
    ) -> None:
        if len(vectors) != len(texts):
            raise ValueError("Every wiki chunk must have an embedding")
        async with self.sessions.begin() as session:
            await session.execute(
                delete(WikiChunkRecord).where(WikiChunkRecord.page_id == page.page_id)
            )
            if texts:
                session.add_all(
                    WikiChunkRecord(
                        page_id=page.page_id,
                        title=page.title,
                        url=page.url,
                        modified=page.modified,
                        chunk_idx=i,
                        content=content,
                        embedding=vector,
                    )
                    for i, (content, vector) in enumerate(zip(texts, vectors))
                )
            await session.execute(
                insert(WikiPageRecord)
                .values(page_id=page.page_id, modified=page.modified)
                .on_conflict_do_update(
                    index_elements=[WikiPageRecord.page_id],
                    set_={"modified": page.modified},
                )
            )

    async def remove_missing_wiki_pages(self, seen: set[str]) -> None:
        if not seen:
            return
        async with self.sessions.begin() as session:
            await session.execute(
                delete(WikiChunkRecord).where(WikiChunkRecord.page_id.not_in(seen))
            )
            await session.execute(
                delete(WikiPageRecord).where(WikiPageRecord.page_id.not_in(seen))
            )

    async def search_wiki(self, vector: list[float], limit: int) -> list[dict]:
        distance = WikiChunkRecord.embedding.cosine_distance(vector)
        statement = (
            select(
                WikiChunkRecord.page_id,
                WikiChunkRecord.title,
                WikiChunkRecord.url,
                WikiChunkRecord.content,
                (1 - distance).label("score"),
            )
            .order_by(distance)
            .limit(limit)
        )
        async with self.sessions() as session:
            result = await session.execute(statement)
            return [dict(row) for row in result.mappings()]

    async def has_wiki_chunks(self) -> bool:
        async with self.sessions() as session:
            return bool(
                await session.scalar(
                    select(select(WikiChunkRecord.id).limit(1).exists())
                )
            )
