from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from bot.context import build_context


class FakeDB:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    async def get_recent_messages(self, chat_id: int, limit: int) -> list[dict]:
        chat_rows = [r for r in self.rows if r["chat_id"] == chat_id]
        chat_rows.sort(key=lambda r: (r["created_at"], r["message_id"]))
        return chat_rows[-limit:]

    async def get_message(self, chat_id: int, message_id: int) -> dict | None:
        for r in self.rows:
            if r["chat_id"] == chat_id and r["message_id"] == message_id:
                return r
        return None


@pytest.mark.asyncio
async def test_context_limit_chronology_and_chat_isolation():
    base_time = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    rows = [
        {
            "chat_id": 1,
            "message_id": 1,
            "username": "alice",
            "full_name": "Alice",
            "text": "msg 1",
            "created_at": base_time + timedelta(seconds=1),
        },
        {
            "chat_id": 2,
            "message_id": 99,
            "username": "intruder",
            "full_name": "Intruder",
            "text": "secret other chat",
            "created_at": base_time + timedelta(seconds=2),
        },
        {
            "chat_id": 1,
            "message_id": 2,
            "username": None,
            "full_name": "Bob",
            "text": "msg 2",
            "created_at": base_time + timedelta(seconds=3),
        },
        {
            "chat_id": 1,
            "message_id": 3,
            "username": "carol",
            "full_name": "Carol",
            "text": "msg 3",
            "created_at": base_time + timedelta(seconds=4),
        },
    ]
    db = FakeDB(rows)

    ctx = await build_context(db=db, chat_id=1, limit=2)
    assert ctx == [
        {"role": "user", "content": "Bob: msg 2"},
        {"role": "user", "content": "carol: msg 3"},
    ]


@pytest.mark.asyncio
async def test_context_adds_out_of_window_reply_without_duplicates():
    base_time = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    rows = [
        {
            "chat_id": 10,
            "message_id": 1,
            "username": "alice",
            "full_name": "Alice",
            "text": "old question",
            "created_at": base_time + timedelta(seconds=1),
        },
        {
            "chat_id": 10,
            "message_id": 2,
            "username": "bob",
            "full_name": "Bob",
            "text": "recent 1",
            "created_at": base_time + timedelta(seconds=2),
        },
        {
            "chat_id": 10,
            "message_id": 3,
            "username": "carol",
            "full_name": "Carol",
            "text": "recent 2",
            "created_at": base_time + timedelta(seconds=3),
        },
    ]
    db = FakeDB(rows)

    # Reply to message_id=1 (outside limit=2) -> should be prepended from DB
    reply_old = SimpleNamespace(
        message_id=1,
        text="old question",
        from_user=SimpleNamespace(username="alice", full_name="Alice"),
    )
    ctx = await build_context(db=db, chat_id=10, limit=2, reply_to_message=reply_old)
    assert ctx == [
        {"role": "user", "content": "alice: old question"},
        {"role": "user", "content": "bob: recent 1"},
        {"role": "user", "content": "carol: recent 2"},
    ]

    # Reply to message_id=2 (already in limit=2) -> must NOT duplicate
    reply_recent = SimpleNamespace(
        message_id=2,
        text="recent 1",
        from_user=SimpleNamespace(username="bob", full_name="Bob"),
    )
    ctx_no_dup = await build_context(
        db=db, chat_id=10, limit=2, reply_to_message=reply_recent
    )
    assert ctx_no_dup == [
        {"role": "user", "content": "bob: recent 1"},
        {"role": "user", "content": "carol: recent 2"},
    ]


@pytest.mark.asyncio
async def test_context_falls_back_to_telegram_reply_if_not_in_db():
    db = FakeDB([])
    reply_msg = SimpleNamespace(
        message_id=50,
        text="pre-bot message",
        from_user=SimpleNamespace(username=None, full_name="Legacy User"),
    )
    ctx = await build_context(db=db, chat_id=10, limit=20, reply_to_message=reply_msg)
    assert ctx == [{"role": "user", "content": "Legacy User: pre-bot message"}]
