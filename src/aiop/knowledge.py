"""Retrieval over the shop's policy documents.

Documents are markdown files split into one passage per `##` section. Passages are
searched by embedding similarity, in memory or in Postgres with pgvector.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from aiop import trace

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "knowledge"


@dataclass(frozen=True)
class Passage:
    id: str
    document: str
    heading: str
    text: str


def load_passages(directory: Path = KNOWLEDGE_DIR) -> list[Passage]:
    passages = []
    for path in sorted(directory.glob("*.md")):
        content = path.read_text()
        title = re.search(r"^# (.+)$", content, re.M)
        document = title.group(1).strip() if title else path.stem
        for section in re.split(r"^## ", content, flags=re.M)[1:]:
            heading, _, body = section.partition("\n")
            slug = re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")
            passages.append(Passage(f"{path.stem}#{slug}", document, heading.strip(), body.strip()))
    if not passages:
        raise RuntimeError(f"no knowledge documents found in {directory}")
    return passages


class Embedder(Protocol):
    name: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class OpenAIEmbedder:
    def __init__(self) -> None:
        from openai import AsyncOpenAI

        self.name = os.environ.get("AIOP_EMBEDDING_MODEL") or "text-embedding-3-small"
        self._client = AsyncOpenAI()

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        with trace.span("embedding", "embed", self.name) as span:
            response = await self._client.embeddings.create(model=self.name, input=list(texts))
            span["input_tokens"] = response.usage.prompt_tokens
        return [d.embedding for d in response.data]


class Index(Protocol):
    async def search(self, query: str, k: int = 3) -> list[Passage]: ...


def _embedding_input(p: Passage) -> str:
    return f"{p.document}: {p.heading}\n{p.text}"


class MemoryIndex:
    def __init__(self, embedder: Embedder, passages: Sequence[Passage]) -> None:
        self._embedder = embedder
        self._passages = list(passages)
        self._vectors: list[list[float]] | None = None

    async def search(self, query: str, k: int = 3) -> list[Passage]:
        if not self._passages:
            return []
        if self._vectors is None:
            self._vectors = await self._embedder.embed([_embedding_input(p) for p in self._passages])
        (q,) = await self._embedder.embed([query])

        def cosine(v: list[float]) -> float:
            norm = math.hypot(*q) * math.hypot(*v)
            return sum(a * b for a, b in zip(q, v)) / norm if norm else 0.0

        ranked = sorted(zip(self._vectors, self._passages), key=lambda x: cosine(x[0]), reverse=True)
        return [p for _, p in ranked[:k]]


def _vector(values: Sequence[float]) -> str:
    return "[" + ",".join(map(str, values)) + "]"


class PgVectorIndex:
    def __init__(
        self, pool: AsyncConnectionPool, embedder: Embedder, table: str = "knowledge_passages"
    ) -> None:
        self._pool = pool
        self._embedder = embedder
        self._table = table

    async def sync(self, passages: Sequence[Passage]) -> bool:
        """Make the table match `passages`. Embeds only if something changed; returns whether it did."""
        fingerprint = hashlib.sha256(
            repr((self._embedder.name, list(passages))).encode()
        ).hexdigest()
        async with self._pool.connection() as conn:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await conn.execute(
                f"""CREATE TABLE IF NOT EXISTS {self._table} (
                    id          text PRIMARY KEY,
                    document    text NOT NULL,
                    heading     text NOT NULL,
                    text        text NOT NULL,
                    fingerprint text NOT NULL,
                    embedding   vector NOT NULL
                )"""
            )
            cursor = await conn.execute(
                f"SELECT count(*) AS n FROM {self._table} WHERE fingerprint = %s", (fingerprint,)
            )
            row = await cursor.fetchone()
            current = row["n"] if isinstance(row, dict) else row[0]
        if current == len(passages):
            return False

        vectors = await self._embedder.embed([_embedding_input(p) for p in passages])
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute(f"DELETE FROM {self._table}")
            for p, v in zip(passages, vectors, strict=True):
                await conn.execute(
                    f"INSERT INTO {self._table} VALUES (%s, %s, %s, %s, %s, %s::vector)",
                    (p.id, p.document, p.heading, p.text, fingerprint, _vector(v)),
                )
        return True

    async def search(self, query: str, k: int = 3) -> list[Passage]:
        (q,) = await self._embedder.embed([query])
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                f"SELECT id, document, heading, text FROM {self._table} "
                "ORDER BY embedding <=> %s::vector LIMIT %s",
                (_vector(q), k),
            )
            rows = await cursor.fetchall()
        return [Passage(**r) if isinstance(r, dict) else Passage(*r) for r in rows]
