"""Storage for the ticket inbox."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool


class TicketStatus(StrEnum):
    PROCESSING = "processing"  # the agent is working on it
    WAITING = "waiting"  # a proposal is waiting for a human
    DONE = "done"  # approved and executed
    REJECTED = "rejected"  # the human rejected the proposal, handle manually
    FAILED = "failed"  # approved, but the shop refused an action, handle manually
    ERROR = "error"  # unexpected error, can be retried


@dataclass
class Ticket:
    id: str
    sender: str
    message: str
    received_on: date
    status: TicketStatus = TicketStatus.PROCESSING
    error: str | None = None
    steps: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    spans: list[dict[str, Any]] = field(default_factory=list)


class TicketStore(Protocol):
    async def create(self, ticket: Ticket) -> None: ...
    async def get(self, id: str) -> Ticket | None: ...
    async def list(self) -> list[Ticket]: ...
    async def update(
        self, id: str, status: TicketStatus, error: str | None, new_steps: list[str]
    ) -> None: ...
    async def add_spans(self, id: str, spans: Sequence[dict[str, Any]]) -> None: ...


class MemoryTicketStore:
    def __init__(self) -> None:
        self._items: dict[str, Ticket] = {}

    async def create(self, ticket: Ticket) -> None:
        self._items[ticket.id] = copy.deepcopy(ticket)

    async def get(self, id: str) -> Ticket | None:
        return copy.deepcopy(self._items.get(id))

    async def list(self) -> list[Ticket]:
        items = sorted(self._items.values(), key=lambda t: t.created_at, reverse=True)
        return copy.deepcopy(items)

    async def update(
        self, id: str, status: TicketStatus, error: str | None, new_steps: list[str]
    ) -> None:
        ticket = self._items[id]
        ticket.status, ticket.error = status, error
        ticket.steps.extend(new_steps)

    async def add_spans(self, id: str, spans: Sequence[dict[str, Any]]) -> None:
        self._items[id].spans.extend(spans)


class PostgresTicketStore:
    COLUMNS = "id, sender, message, received_on, status, error, steps, created_at, spans"

    def __init__(self, pool: "AsyncConnectionPool") -> None:
        self._pool = pool

    async def setup(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """CREATE TABLE IF NOT EXISTS tickets (
                    id          text PRIMARY KEY,
                    sender      text NOT NULL,
                    message     text NOT NULL,
                    received_on date NOT NULL,
                    status      text NOT NULL,
                    error       text,
                    steps       text[] NOT NULL DEFAULT '{}',
                    created_at  timestamptz NOT NULL
                )"""
            )
            await conn.execute(
                "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS spans jsonb NOT NULL DEFAULT '[]'"
            )

    async def create(self, ticket: Ticket) -> None:
        from psycopg.types.json import Jsonb

        async with self._pool.connection() as conn:
            await conn.execute(
                f"INSERT INTO tickets ({self.COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (ticket.id, ticket.sender, ticket.message, ticket.received_on, ticket.status,
                 ticket.error, ticket.steps, ticket.created_at, Jsonb(ticket.spans)),
            )

    async def add_spans(self, id: str, spans: Sequence[dict[str, Any]]) -> None:
        from psycopg.types.json import Jsonb

        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE tickets SET spans = spans || %s WHERE id = %s", (Jsonb(list(spans)), id)
            )

    async def get(self, id: str) -> Ticket | None:
        rows = await self._select("WHERE id = %s", (id,))
        return rows[0] if rows else None

    async def list(self) -> list[Ticket]:
        return await self._select("ORDER BY created_at DESC", ())

    async def _select(self, suffix: str, params: tuple) -> list[Ticket]:
        async with self._pool.connection() as conn:
            cursor = await conn.execute(f"SELECT {self.COLUMNS} FROM tickets {suffix}", params)
            rows = await cursor.fetchall()
        return [Ticket(**{**row, "status": TicketStatus(row["status"])}) for row in rows]

    async def update(
        self, id: str, status: TicketStatus, error: str | None, new_steps: list[str]
    ) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE tickets SET status = %s, error = %s, steps = steps || %s::text[] "
                "WHERE id = %s",
                (status, error, new_steps, id),
            )
