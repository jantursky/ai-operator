"""Storage backends. The Postgres one needs psycopg 3 and psycopg-pool."""

import copy
from typing import TYPE_CHECKING

from .core import Proposal

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool


class MemoryStore:
    def __init__(self) -> None:
        self._items: dict[str, Proposal] = {}

    async def insert(self, proposal: Proposal) -> Proposal:
        stored = self._items.setdefault(proposal.id, copy.deepcopy(proposal))
        return copy.deepcopy(stored)

    async def get(self, id: str) -> Proposal | None:
        return copy.deepcopy(self._items.get(id))

    async def replace(self, expected: Proposal, new: Proposal) -> bool:
        stored = self._items.get(expected.id)
        if stored is None or (stored.version, stored.status) != (expected.version, expected.status):
            return False
        self._items[expected.id] = copy.deepcopy(new)
        return True


class PostgresStore:
    def __init__(self, pool: "AsyncConnectionPool") -> None:
        self._pool = pool

    async def setup(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS countersign_proposals "
                "(id text PRIMARY KEY, data jsonb NOT NULL)"
            )

    async def insert(self, proposal: Proposal) -> Proposal:
        from psycopg.types.json import Jsonb

        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO countersign_proposals (id, data) VALUES (%s, %s) "
                "ON CONFLICT (id) DO NOTHING",
                (proposal.id, Jsonb(proposal.to_dict())),
            )
        stored = await self.get(proposal.id)
        assert stored is not None
        return stored

    async def get(self, id: str) -> Proposal | None:
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT data FROM countersign_proposals WHERE id = %s", (id,)
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        data = row["data"] if isinstance(row, dict) else row[0]
        return Proposal.from_dict(data)

    async def replace(self, expected: Proposal, new: Proposal) -> bool:
        from psycopg.types.json import Jsonb

        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "UPDATE countersign_proposals SET data = %s "
                "WHERE id = %s AND (data->>'version')::int = %s AND data->>'status' = %s",
                (Jsonb(new.to_dict()), expected.id, expected.version, str(expected.status)),
            )
            return cursor.rowcount == 1
