"""What the agent may do on its own, and what waits for a human.

Everything waits by default. A rule only decides whether a freshly created proposal is
approved automatically; the shop's own checks and limits apply either way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, ConfigDict, Field

import langgraph_countersign as cs
from aiop.shop.service import AUTO_REFUND_LIMIT_CENTS

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refund: bool = False
    refund_max_cents: int = Field(default=5_000, ge=1, le=AUTO_REFUND_LIMIT_CENTS)
    complaint: bool = False
    shipment: bool = False
    clarify: bool = False
    reject: bool = False
    escalate: bool = False

    def allows(self, outcome: str | None, proposal: cs.Approval) -> bool:
        if proposal.status is not cs.Status.PENDING or proposal.context.get("missing_source"):
            return False
        email = next((a for a in proposal.actions if a.kind == "send_email"), None)
        if email is None or not email.args.get("body", "").strip():
            return False

        kinds = {a.kind for a in proposal.actions}
        # Decided by what would actually be executed, not only by the outcome label.
        if "refund" in kinds:
            amount = sum(
                a.args["expected_amount_cents"] for a in proposal.actions if a.kind == "refund"
            )
            return outcome == "refund" and self.refund and amount <= self.refund_max_cents
        if "open_complaint" in kinds:
            return outcome == "complaint" and self.complaint
        if kinds != {"send_email"}:
            return False
        return {
            "shipment": self.shipment,
            "clarify": self.clarify,
            "reject": self.reject,
            "escalate": self.escalate,
        }.get(outcome or "", False)


class RulesStore(Protocol):
    async def get(self) -> Rules: ...
    async def set(self, rules: Rules) -> None: ...


class MemoryRulesStore:
    def __init__(self) -> None:
        self._rules = Rules()

    async def get(self) -> Rules:
        return self._rules.model_copy()

    async def set(self, rules: Rules) -> None:
        self._rules = rules.model_copy()


class PostgresRulesStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def setup(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS operator_rules "
                "(id boolean PRIMARY KEY DEFAULT true CHECK (id), data jsonb NOT NULL)"
            )

    async def get(self) -> Rules:
        async with self._pool.connection() as conn:
            cursor = await conn.execute("SELECT data FROM operator_rules")
            row = await cursor.fetchone()
        if row is None:
            return Rules()
        return Rules.model_validate(row["data"] if isinstance(row, dict) else row[0])

    async def set(self, rules: Rules) -> None:
        from psycopg.types.json import Jsonb

        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO operator_rules (data) VALUES (%s) "
                "ON CONFLICT (id) DO UPDATE SET data = excluded.data",
                (Jsonb(rules.model_dump()),),
            )
