"""XWiki REST ingestion, incremental synchronization and vector search."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx

from bot.config import Settings
from bot.db import Database

logger = logging.getLogger(__name__)
if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer
PAGE_SIZE = 100
CHUNK_CHARS = 1200
# Only reference material; exclude riding technique and all administrative/unrelated spaces.
ALLOWED_ROOT_SPACES = {"Main", "meropriyatiya", "proizvoditeli", "uzly"}


@dataclass(frozen=True)
class WikiPage:
    page_id: str
    title: str
    url: str
    modified: datetime
    space: str
    content: str


def _modified(value: object) -> datetime:
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        return datetime.fromtimestamp(int(value) / 1000, tz=UTC)
    return datetime.fromisoformat(str(value))


def _space_path(space: str) -> str:
    return "/".join(f"spaces/{quote(part, safe='')}" for part in space.split("."))


def _chunks(text: str) -> list[str]:
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    result: list[str] = []
    current: list[str] = []
    size = 0
    for paragraph in paragraphs:
        if len(paragraph) > CHUNK_CHARS:
            if current:
                result.append("\n\n".join(current))
                current, size = [], 0
            result.extend(
                paragraph[i : i + CHUNK_CHARS]
                for i in range(0, len(paragraph), CHUNK_CHARS)
            )
            continue
        if current and size + len(paragraph) + 2 > CHUNK_CHARS:
            result.append("\n\n".join(current))
            current, size = [], 0
        current.append(paragraph)
        size += len(paragraph) + 2
    if current:
        result.append("\n\n".join(current))
    return result


def _wiki_to_text(value: str) -> str:
    value = re.sub(r"\{\{(?:/)?[^{}]*\}\}", "", value)
    value = re.sub(r"\[\[([^]|>]+)(?:>>[^]]+)?\]\]", r"\1", value)
    value = re.sub(r"(?m)^\s*(?:={1,6}|\*+|#+)\s*", "", value)
    value = re.sub(r"(?m)\s*={1,6}\s*$", "", value)
    return value.replace("**", "").strip()


class WikiClient:
    def __init__(self, settings: Settings) -> None:
        self.base = settings.WIKI_BASE_URL.rstrip("/")
        auth = (
            (settings.WIKI_USERNAME, settings.WIKI_PASSWORD)
            if settings.WIKI_USERNAME
            else None
        )
        self.http = httpx.AsyncClient(
            timeout=45,
            follow_redirects=True,
            auth=auth,
            headers={"Accept": "application/json"},
        )

    async def close(self) -> None:
        await self.http.aclose()

    async def _get_all(self, path: str, key: str) -> list[dict]:
        result: list[dict] = []
        start = 0
        while True:
            response = await self.http.get(
                f"{self.base}/{path}", params={"start": start, "number": PAGE_SIZE}
            )
            response.raise_for_status()
            data = response.json()
            batch = data.get(key, [])
            result.extend(batch)
            if len(batch) < PAGE_SIZE:
                return result
            start += len(batch)

    async def pages(self) -> list[WikiPage]:
        spaces = await self._get_all("spaces", "spaces")
        pages: list[WikiPage] = []
        for item in spaces:
            space = item["id"].split(":", 1)[-1]
            if space.split(".", 1)[0] not in ALLOWED_ROOT_SPACES:
                continue
            summaries = await self._get_all(
                f"{_space_path(space)}/pages", "pageSummaries"
            )
            for summary in summaries:
                name = summary["name"]
                response = await self.http.get(
                    f"{self.base}/{_space_path(space)}/pages/{quote(name, safe='')}"
                )
                response.raise_for_status()
                data = response.json()
                pages.append(
                    WikiPage(
                        data["id"],
                        data["title"],
                        data["xwikiAbsoluteUrl"],
                        _modified(data["modified"]),
                        space,
                        _wiki_to_text(data.get("content", "")),
                    )
                )
        return pages


@lru_cache(maxsize=2)
def _model(name: str) -> SentenceTransformer:
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(name)


def embed(texts: list[str], model_name: str) -> list[list[float]]:
    return [
        vector.tolist()
        for vector in _model(model_name).encode(texts, normalize_embeddings=True)
    ]


class WikiRAG:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db, self.settings = db, settings
        self.client = WikiClient(settings)

    async def sync_once(self) -> int:
        pages = await self.client.pages()
        seen: set[str] = set()
        updated = 0
        for page in pages:
            seen.add(page.page_id)
            old = await self.db.get_wiki_modified(page.page_id)
            if old is not None and old >= page.modified:
                continue
            texts = _chunks(page.content)
            vectors = (
                await asyncio.to_thread(
                    embed, texts, self.settings.WIKI_EMBEDDING_MODEL
                )
                if texts
                else []
            )
            await self.db.replace_wiki_page(page, vectors, texts)
            updated += 1
        # Never wipe a populated index after a transient/empty API response.
        if pages:
            await self.db.remove_missing_wiki_pages(seen)
        logger.info(
            "Wiki sync complete: %d pages updated, %d pages seen", updated, len(seen)
        )
        return updated

    async def run(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                try:
                    await self.sync_once()
                except Exception:
                    logger.exception("Wiki synchronization failed; will retry")
                try:
                    await asyncio.wait_for(
                        stop.wait(), self.settings.WIKI_SYNC_INTERVAL_SECONDS
                    )
                except TimeoutError:
                    pass
        finally:
            await self.client.close()

    async def search(self, query: str) -> list[dict]:
        if not await self.db.has_wiki_chunks():
            return []
        vector = await asyncio.to_thread(
            embed, [query], self.settings.WIKI_EMBEDDING_MODEL
        )
        return await self.db.search_wiki(vector[0], self.settings.WIKI_TOP_K)
