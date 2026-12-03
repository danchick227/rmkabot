import json
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest

from bot.config import Settings
from bot.db import Database
from bot.wiki import WikiClient, WikiPage, WikiRAG, _chunks, _rerank, _wiki_to_text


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

    async def embed(texts):
        return [[0.1] * 1024 for _ in texts]

    monkeypatch.setattr(rag, "embed", embed)
    try:
        assert await rag.sync_once() == 1
        assert await rag.sync_once() == 0
        assert len(db.replacements) == 1
        pages.clear()
        assert await rag.sync_once() == 0
        assert db.removed == [{"one"}, {"one"}]
    finally:
        await rag.client.close()
        await rag.embeddings.aclose()


@pytest.mark.asyncio
async def test_embeddings_use_remote_service_for_sync_and_search():
    requests = []

    def respond(request):
        requests.append(request)
        assert request.url == "http://embeddings:80/embed"
        assert request.headers["content-type"] == "application/json"
        inputs = json.loads(request.content)["inputs"]
        return httpx.Response(200, json=[[0.1] * 1024 for _ in inputs])

    class FakeDB:
        async def has_wiki_chunks(self):
            return True

        async def search_wiki(self, vector, limit):
            assert len(vector) == 1024
            assert limit == 20
            return [{"title": "page", "content": "found", "score": 0.8}]

    rag = WikiRAG(
        cast(Database, FakeDB()),
        Settings.model_construct(EMBEDDINGS_URL="http://embeddings:80/"),
    )
    await rag.embeddings.aclose()
    rag.embeddings = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        assert len(await rag.embed(["one", "two"])) == 2
        assert await rag.search("question") == [
            {"title": "page", "content": "found", "score": 0.8}
        ]
        assert len(requests) == 2
        assert await rag.embed([]) == []
        assert len(requests) == 2
    finally:
        await rag.client.close()
        await rag.embeddings.aclose()


@pytest.mark.asyncio
async def test_invalid_embedding_response_does_not_replace_page():
    rag = WikiRAG(cast(Database, object()), Settings.model_construct())
    await rag.embeddings.aclose()
    rag.embeddings = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[[1.0]]))
    )
    try:
        with pytest.raises(ValueError, match="Invalid embedding response"):
            await rag.embed(["text"])
    finally:
        await rag.client.close()
        await rag.embeddings.aclose()


def test_long_paragraph_remains_searchable():
    assert _chunks("a" * 1500) == ["a" * 1200, "a" * 300]


def test_rerank_promotes_relevant_title_and_content():
    matches = [
        {"title": "Другая тема", "content": "Совсем другие данные", "score": 0.82},
        {"title": "Модель двигателя", "content": "Вес двигателя 15 кг", "score": 0.72},
        {"title": "Детали двигателя", "content": "Данные о ремонте", "score": 0.75},
    ]
    assert _rerank("вес двигателя", matches, 2) == [matches[1], matches[2]]


def test_rerank_falls_back_to_vector_score_without_words():
    matches = [
        {"title": "Первый", "content": "", "score": 0.5},
        {"title": "Второй", "content": "", "score": 0.8},
    ]
    assert _rerank("и в", matches, 1) == [matches[1]]


def test_rerank_matches_inflected_russian_words():
    matches = [
        {"title": "Другое", "content": "Не о моторах", "score": 0.8},
        {"title": "Двигатель", "content": "Устройство двигателя", "score": 0.75},
    ]
    assert _rerank("двигателя", matches, 1) == [matches[1]]


def test_xwiki_source_links_are_readable():
    assert (
        _wiki_to_text("= Узлы =\n* [[Двигатели>>doc:uzly.dvigateli.WebHome]]")
        == "Узлы\nДвигатели"
    )


@pytest.mark.asyncio
async def test_embeddings_split_batches_and_retry_network_error(monkeypatch):
    requests = []
    delays = []

    def respond(request):
        inputs = json.loads(request.content)["inputs"]
        requests.append(inputs)
        if len(requests) == 1:
            raise httpx.ReadError("connection dropped")
        return httpx.Response(200, json=[[float(i)] * 1024 for i in range(len(inputs))])

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr("bot.wiki.asyncio.sleep", sleep)
    rag = WikiRAG(
        cast(Database, object()),
        Settings.model_construct(WIKI_EMBEDDING_BATCH_SIZE=2),
    )
    await rag.embeddings.aclose()
    rag.embeddings = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        vectors = await rag.embed(["one", "two", "three"])
        assert requests == [["one", "two"], ["one", "two"], ["three"]]
        assert delays == [1]
        assert [vector[0] for vector in vectors] == [0.0, 1.0, 0.0]
    finally:
        await rag.client.close()
        await rag.embeddings.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("status, expected_calls", [(503, 4), (400, 1)])
async def test_embedding_http_error_retry_policy(monkeypatch, status, expected_calls):
    calls = []
    delays = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, json={"error": "unavailable"})

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr("bot.wiki.asyncio.sleep", sleep)
    rag = WikiRAG(cast(Database, object()), Settings.model_construct())
    await rag.embeddings.aclose()
    rag.embeddings = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await rag.embed(["text"])
        assert len(calls) == expected_calls
        assert delays == ([1, 2, 4] if status == 503 else [])
    finally:
        await rag.client.close()
        await rag.embeddings.aclose()


@pytest.mark.asyncio
async def test_failed_embedding_batch_leaves_page_untouched():
    class FakeDB:
        def __init__(self):
            self.replacements = []
            self.removed = []

        async def get_wiki_modified(self, page_id):
            return None

        async def replace_wiki_page(self, page, vectors, texts):
            self.replacements.append(page.page_id)

        async def remove_missing_wiki_pages(self, seen):
            self.removed.append(seen)

    db = FakeDB()
    rag = WikiRAG(cast(Database, db), Settings.model_construct())
    pages = [
        WikiPage(
            name, name, "https://example.org", datetime(2026, 1, 1, tzinfo=UTC),
            "Main", f"Content of {name}",
        )
        for name in ("failed", "good")
    ]

    async def get_pages():
        return pages

    async def embed(texts):
        if texts == ["Content of failed"]:
            raise httpx.ReadError("connection dropped")
        return [[0.1] * 1024 for _ in texts]

    rag.client.pages = get_pages
    rag.embed = embed
    try:
        with pytest.raises(RuntimeError, match="Failed to index 1"):
            await rag.sync_once()
        assert db.replacements == ["good"]
        assert db.removed == [{"failed", "good"}]
    finally:
        await rag.client.close()
        await rag.embeddings.aclose()
