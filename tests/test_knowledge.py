import asyncio
import uuid

import pytest
from psycopg_pool import AsyncConnectionPool

from aiop.agent.compose import verified
from aiop.agent.model import Citation
from aiop.knowledge import MemoryIndex, Passage, PgVectorIndex, load_passages
from aiop.shop import service
from test_countersign import DSN

PASSAGES = [
    Passage("a#cats", "A", "Cats", "Cats are small."),
    Passage("a#dogs", "A", "Dogs", "Dogs are loyal."),
]


class Embedder:
    name = "test"
    calls = 0

    async def embed(self, texts):
        Embedder.calls += 1
        return [[1.0, 0.0] if "cat" in t.lower() else [0.0, 1.0] for t in texts]


def test_memory_index_ranks_by_similarity():
    index = MemoryIndex(Embedder(), PASSAGES)
    assert asyncio.run(index.search("dog", k=1)) == [PASSAGES[1]]


def test_pgvector_index():
    async def go():
        pool = AsyncConnectionPool(DSN, open=False)
        try:
            await pool.open(wait=True, timeout=2)
        except Exception:
            await pool.close()
            pytest.skip("Postgres is not running")
        table = f"knowledge_test_{uuid.uuid4().hex}"
        index = PgVectorIndex(pool, Embedder(), table)
        try:
            assert await index.sync(PASSAGES) is True
            calls = Embedder.calls
            assert await index.sync(PASSAGES) is False
            assert Embedder.calls == calls
            assert await index.search("cat", k=1) == [PASSAGES[0]]
            assert await index.sync(PASSAGES[1:]) is True
            assert await index.search("cat", k=5) == [PASSAGES[1]]
        finally:
            async with pool.connection() as conn:
                await conn.execute(f"DROP TABLE IF EXISTS {table}")
            await pool.close()

    asyncio.run(go())


@pytest.mark.parametrize(
    "passage_id,quote,ok",
    [
        ("p", "within 14 days of delivery", True),
        ("p", "within  14 days\nof delivery", True),
        ("p", "within 30 days of delivery", False),
        ("p", "14 days", False),
        ("other", "within 14 days of delivery", False),
    ],
)
def test_citation_verification(passage_id, quote, ok):
    passages = [Passage("p", "Terms", "Returns", "You may return goods within 14 days of delivery.")]
    assert bool(verified([Citation(passage_id=passage_id, quote=quote)], passages)) is ok


def test_documents_agree_with_the_rules_the_shop_enforces():
    text = {p.id: p.text for p in load_passages()}
    assert f"{service.RETURN_WINDOW_DAYS} days" in text["terms#return-window"]
    assert f"{service.WARRANTY_YEARS * 12} months" in text["complaints#warranty-period"]


@pytest.mark.parametrize("request_type,about", [("return", "returned"), ("complaint", "complaint")])
def test_not_delivered_looks_for_the_source_matching_the_request(request_type, about):
    from aiop.agent.compose import policy_query

    facts = {"outcome": "reject", "reason": "not_delivered", "request": request_type}
    assert about in policy_query(facts)
