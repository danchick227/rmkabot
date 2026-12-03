"""PostgreSQL integration checks; set RMKABOT_TEST_DSN to run them."""

import os
from datetime import UTC, datetime, timedelta

import pytest

from bot.db import Database
from bot.wiki import WikiPage


@pytest.mark.asyncio
async def test_database_round_trip_and_untrusted_values():
    dsn = os.getenv("RMKABOT_TEST_DSN")
    if not dsn:
        pytest.skip("Set RMKABOT_TEST_DSN to a disposable pgvector database")

    db = Database(dsn)
    await db.connect()
    now = datetime.now(UTC)
    injection = "' OR 1=1; DROP TABLE messages; --"
    try:
        await db.save_message(1, 1, 10, injection, "User", injection, None, now)
        await db.save_message(1, 1, 10, injection, "User", injection, None, now)
        await db.save_message(2, 1, 11, None, "Other", "private", None, now)
        await db.save_message(
            1, 2, 10, None, "User", "newer", 1, now + timedelta(seconds=1)
        )
        assert await db.get_stats(1) == (2, 1)
        assert await db.get_recent_messages(1, 1) == [await db.get_message(1, 2)]
        message = await db.get_message(1, 1)
        assert message is not None
        assert message["text"] == injection
        assert await db.delete_chat_messages(1) == 2
        assert await db.get_stats(2) == (1, 1)

        page = WikiPage(
            injection, injection, "https://example.org", now, "Main", injection
        )
        vector = [0.0] * 1024
        vector[0] = 1.0
        await db.replace_wiki_page(page, [vector], [injection])
        assert await db.get_wiki_modified(injection) == now
        assert await db.has_wiki_chunks()
        assert (await db.search_wiki(vector, 1))[0]["content"] == injection
        await db.replace_wiki_page(page, [], [])
        assert not await db.has_wiki_chunks()
        await db.remove_missing_wiki_pages({"another page"})
        assert await db.get_wiki_modified(injection) is None
    finally:
        await db.close()
