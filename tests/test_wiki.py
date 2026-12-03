from datetime import UTC, datetime
from typing import cast

import httpx
import pytest

from bot.config import Settings
from bot.db import Database
from bot.wiki import WikiClient, WikiPage, WikiRAG, _chunks, _wiki_to_text


@pytest.mark.asyncio
async def test_client_filters_spaces_and_paginates(monkeypatch):
    client = WikiClient(Settings.model_construct())
    calls = []

    async def get(url, params=None):
        calls.append(url)
        if url.endswith("/spaces"):
            data = {
                "spaces": [
                    {"id": f"xwiki:{space}"}
                    for space in ("Main", "tekhnika", "Help", "uzly.dvigateli")
                ]
            }
        elif url.endswith("/pages"):
            data = {"pageSummaries": [{"name": "WebHome"}]}
        else:
            data = {
                "id": "xwiki:uzly.dvigateli.WebHome",
                "title": "Двигатели",
                "xwikiAbsoluteUrl": "https://endurowiki.ru/bin/view/uzly/dvigateli/",
                "modified": "1700000000000",
                "content": "Двигатели",
            }
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(client.http, "get", get)
    try:
        pages = await client.pages()
        assert len(pages) == 2
        assert not any("tekhnika" in url or "Help" in url for url in calls)
        assert pages[0].modified.tzinfo is not None
        assert pages[0].modified.year == 2023
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_sync_updates_changed_pages_and_removes_missing(monkeypatch):
    modified = datetime(2026, 1, 1, tzinfo=UTC)
    pages = [
        WikiPage(
            "one",
            "Title",
            "https://endurowiki.ru/bin/view/Main/",
            modified,
            "Main",
            "Useful content",
        )
    ]

    class FakeDB:
        def __init__(self):
            self.old = None
            self.replacements = []
            self.removed = []

        async def get_wiki_modified(self, page_id):
            return self.old

        async def replace_wiki_page(self, page, vectors, texts):
            self.replacements.append((page.page_id, texts, vectors))
            self.old = page.modified

        async def remove_missing_wiki_pages(self, seen):
            self.removed.append(seen)

    db = FakeDB()
    rag = WikiRAG(cast(Database, db), Settings.model_construct())

    async def get_pages():
        return pages

    rag.client.pages = get_pages
    monkeypatch.setattr(
        "bot.wiki.embed", lambda texts, model: [[0.1] * 1024 for _ in texts]
    )
    try:
        assert await rag.sync_once() == 1
        assert await rag.sync_once() == 0
        assert len(db.replacements) == 1
        pages.clear()
        assert await rag.sync_once() == 0
        assert db.removed == [{"one"}, {"one"}]
    finally:
        await rag.client.close()


def test_long_paragraph_remains_searchable():
    assert _chunks("a" * 1500) == ["a" * 1200, "a" * 300]


def test_xwiki_source_links_are_readable():
    assert (
        _wiki_to_text("= Узлы =\n* [[Двигатели>>doc:uzly.dvigateli.WebHome]]")
        == "Узлы\nДвигатели"
    )
