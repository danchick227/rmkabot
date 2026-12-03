"""XWiki REST ingestion, incremental synchronization and vector search."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from bot.config import Settings
from bot.db import Database

logger = logging.getLogger(__name__)
PAGE_SIZE = 100
CHUNK_CHARS = 1200
# Only reference material; exclude riding technique and all administrative/unrelated spaces.
ALLOWED_ROOT_SPACES = {"Main", "meropriyatiya", "proizvoditeli", "uzly"}
SEARCH_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
SEARCH_STOP_WORDS = {
    "а", "в", "во", "где", "для", "и", "из", "как", "на", "о", "об",
    "от", "по", "про", "с", "со", "у", "что", "это", "этот", "эта",
}
EMBEDDING_RETRY_DELAYS = (1, 2, 4)
RETRYABLE_EMBEDDING_STATUSES = {429, 500, 502, 503, 504}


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


def _search_terms(text: str) -> set[str]:
    return {
        word[:5] if len(word) >= 6 else word
        for word in SEARCH_WORDS.findall(text.casefold().replace("ё", "е"))
        if len(word) > 2 and word not in SEARCH_STOP_WORDS
    }


def _rerank(query: str, matches: list[dict], limit: int) -> list[dict]:
    """Combine vector similarity with lexical evidence from titles and chunks."""
    terms = _search_terms(query)

    def relevance(match: dict) -> float:
        semantic = max(0.0, min(1.0, float(match["score"])))
        if not terms:
            return semantic
        title = _search_terms(match["title"])
        content = _search_terms(match["content"])
        title_overlap = len(terms & title) / len(terms)
        content_overlap = len(terms & content) / len(terms)
        # The vector score remains dominant; lexical overlap resolves near ties.
        return 0.7 * semantic + 0.2 * title_overlap + 0.1 * content_overlap

    return sorted(matches, key=relevance, reverse=True)[:limit]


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


class WikiRAG:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db, self.settings = db, settings
        self.client = WikiClient(settings)
        self.embeddings = httpx.AsyncClient(timeout=120)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        batch_size = max(1, self.settings.WIKI_EMBEDDING_BATCH_SIZE)
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            for attempt in range(len(EMBEDDING_RETRY_DELAYS) + 1):
                try:
                    response = await self.embeddings.post(
                        f"{self.settings.EMBEDDINGS_URL.rstrip('/')}/embed",
                        json={"inputs": batch},
                    )
                    response.raise_for_status()
                    batch_vectors = response.json()
                    self._validate_vectors(batch_vectors, len(batch))
                    vectors.extend(batch_vectors)
                    break
                except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                    retryable = isinstance(exc, httpx.RequestError) or (
                        exc.response.status_code in RETRYABLE_EMBEDDING_STATUSES
                    )
                    if not retryable or attempt == len(EMBEDDING_RETRY_DELAYS):
                        raise
                    delay = EMBEDDING_RETRY_DELAYS[attempt]
                    logger.warning(
                        "Embedding batch %d-%d failed (%s); retrying in %ds",
                        start, start + len(batch), type(exc).__name__, delay,
                    )
                    await asyncio.sleep(delay)
        return vectors

    def _validate_vectors(self, vectors: object, count: int) -> None:
        dim = self.settings.WIKI_EMBEDDING_DIM
        if (
            not isinstance(vectors, list)
            or len(vectors) != count
            or any(
                not isinstance(vector, list)
                or len(vector) != dim
                or any(
                    not isinstance(value, (int, float))
                    or isinstance(value, bool)
                    or not math.isfinite(value)
                    for value in vector
                )
                for vector in vectors
            )
        ):
            raise ValueError(
                f"Invalid embedding response (expected {dim} dimensions per text)"
            )

    async def sync_once(self) -> int:
        pages = await self.client.pages()
        seen: set[str] = set()
        updated = 0
        failed = 0
        for page in pages:
            seen.add(page.page_id)
            old = await self.db.get_wiki_modified(page.page_id)
            if old is not None and old >= page.modified:
                continue
            texts = _chunks(page.content)
            try:
                vectors = await self.embed(texts)
                await self.db.replace_wiki_page(page, vectors, texts)
                updated += 1
            except (httpx.HTTPError, ValueError):
                logger.exception("Failed to index wiki page %s; will retry", page.page_id)
                failed += 1
        # Never wipe a populated index after a transient/empty API response.
        if pages:
            await self.db.remove_missing_wiki_pages(seen)
        logger.info(
            "Wiki sync complete: %d pages updated, %d pages seen, %d failed",
            updated, len(seen), failed,
        )
        if failed:
            raise RuntimeError(f"Failed to index {failed} wiki page(s)")
        return updated

    async def run(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                interval = self.settings.WIKI_SYNC_INTERVAL_SECONDS
                try:
                    await self.sync_once()
                except Exception:
                    logger.exception("Wiki synchronization failed; will retry")
                    interval = min(interval, 60)
                try:
                    await asyncio.wait_for(stop.wait(), interval)
                except TimeoutError:
                    pass
        finally:
            await self.client.close()
            await self.embeddings.aclose()

    async def search(self, query: str) -> list[dict]:
        if not await self.db.has_wiki_chunks():
            return []
        vector = await self.embed([query])
        candidates = await self.db.search_wiki(
            vector[0], max(self.settings.WIKI_CANDIDATE_K, self.settings.WIKI_TOP_K)
        )
        return _rerank(query, candidates, self.settings.WIKI_TOP_K)
