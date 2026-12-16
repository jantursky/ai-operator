"""Ties tickets, the agent graph and approvals together. Used by both the API and the CLI."""

import asyncio
import os
import sys
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import langgraph_countersign as cs
from aiop import migrate, trace
from aiop.agent.compose import compose, reply_facts
from aiop.agent.graph import build_actions, build_graph, call_tool
from aiop.agent.model import Model
from aiop.approvals import Approvals
from aiop.knowledge import Index, OpenAIEmbedder, PgVectorIndex, load_passages
from aiop.rules import MemoryRulesStore, PostgresRulesStore, RulesStore
from aiop.tickets import (
    MemoryTicketStore,
    PostgresTicketStore,
    Ticket,
    TicketStatus,
    TicketStore,
)

DEFAULT_DATABASE_URL = "postgresql://aiop:aiop@127.0.0.1:5433/aiop"


def database_url() -> str:
    return os.environ.get("AIOP_DATABASE_URL") or DEFAULT_DATABASE_URL


def unwrap(e: BaseException) -> BaseException:
    # The MCP client runs in task groups, which wrap the real error in ExceptionGroups.
    while isinstance(e, BaseExceptionGroup) and len(e.exceptions) == 1:
        e = e.exceptions[0]
    return e


def describe(e: BaseException) -> str:
    e = unwrap(e)
    return f"{type(e).__name__}: {e}"


@asynccontextmanager
async def shop_session(db: Path) -> AsyncIterator[ClientSession]:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "aiop.mcp.server"],
        # Only the DB location is passed on; the shop process has no use for the API key.
        env={"AIOP_DB": str(db)},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


class Invalid(Exception):
    """The reviewer asked for something that cannot be proposed."""


@dataclass
class Details:
    ticket: Ticket
    proposal: cs.Approval | None
    outcome: str | None
    reason: str | None
    order_items: list[dict[str, Any]]


class Operator:
    def __init__(
        self,
        model: Model,
        index: Index,
        shop_db: Path,
        tickets: TicketStore,
        approvals: Approvals,
        checkpointer: Any,
        rules: RulesStore,
        echo: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.rules = rules
        self.model = model
        self.index = index
        self.shop_db = shop_db
        self.tickets = tickets
        self.approvals = approvals
        self._checkpointer = checkpointer
        self._echo = echo
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._slots = asyncio.Semaphore(3)

    async def create(self, sender: str, message: str, received_on: date | None = None) -> str:
        ticket = Ticket(str(uuid.uuid4()), sender, message, received_on or date.today())
        await self.tickets.create(ticket)
        return ticket.id

    async def advance(self, id: str) -> None:
        """Run the ticket as far as it can go: to the approval pause, or to the end.

        Safe to call at any time, including after a crash or restart.
        """
        async with self._locks[id], self._slots:
            with trace.recording() as spans:
                try:
                    fresh = await self._proposal(id) is None
                    await self._advance(id)
                    if fresh and await self._approve_by_rule(id):
                        await self._advance(id)
                finally:
                    if spans:
                        await self.tickets.add_spans(id, spans)

    async def _proposal(self, id: str) -> cs.Approval | None:
        try:
            return await self.approvals.get(id)
        except cs.NotFound:
            return None

    async def _approve_by_rule(self, id: str) -> bool:
        """Approve a proposal this run has just created, if the rules allow it.

        Only ever called for new proposals: changing the rules later does not release
        tickets that are already waiting for a human.
        """
        proposal = await self._proposal(id)
        if proposal is None:
            return False
        outcome = (await self._state(id)).get("outcome")
        if not (await self.rules.get()).allows(outcome, proposal):
            return False
        await self.approvals.approve(id, version=proposal.version, by="rule")
        return True

    async def _advance(self, id: str) -> None:
        ticket = await self.tickets.get(id)
        if ticket is None:
            raise cs.NotFound(id)
        steps: list[str] = []

        def log(line: str) -> None:
            steps.append(line)
            self._echo(line)

        config = {"configurable": {"thread_id": id}}
        error = None
        try:
            async with shop_session(self.shop_db) as session:
                graph = build_graph(
                    self.model, self.index, session, self.approvals, self._checkpointer, log
                )
                snapshot = await graph.aget_state(config)
                if not snapshot.values:
                    await graph.ainvoke(
                        {
                            "ticket_id": id,
                            "sender": ticket.sender,
                            "message": ticket.message,
                            "received_on": ticket.received_on.isoformat(),
                        },
                        config,
                    )
                elif snapshot.interrupts:
                    if (await self.approvals.get(id)).status is not cs.Status.PENDING:
                        await graph.ainvoke(Command(resume=True), config)
                elif snapshot.next:
                    await graph.ainvoke(None, config)
        except Exception as e:
            if isinstance(unwrap(e), cs.Busy):
                # Another worker is executing this approval and will record how it ended.
                return
            error = describe(e)
            log(f"  error: {error}")

        status = TicketStatus.ERROR if error else await self._status(id)
        await self.tickets.update(id, status, error, steps)

    async def _status(self, id: str) -> TicketStatus:
        proposal = await self.approvals.get(id)
        return {
            cs.Status.PENDING: TicketStatus.WAITING,
            cs.Status.DONE: TicketStatus.DONE,
            cs.Status.REJECTED: TicketStatus.REJECTED,
            cs.Status.FAILED: TicketStatus.FAILED,
        }.get(proposal.status, TicketStatus.ERROR)

    async def recover(self) -> None:
        """Pick up tickets that a previous process left unfinished."""
        for ticket in await self.tickets.list():
            if ticket.status is TicketStatus.PROCESSING:
                await self.advance(ticket.id)
            elif ticket.status is TicketStatus.WAITING:
                # Decided, but the process died before the run was resumed.
                if (await self.approvals.get(ticket.id)).status is not cs.Status.PENDING:
                    await self.advance(ticket.id)

    async def _state(self, id: str) -> dict[str, Any]:
        saved = await self._checkpointer.aget_tuple({"configurable": {"thread_id": id}})
        return saved.checkpoint["channel_values"] if saved else {}

    async def details(self, id: str) -> Details:
        ticket = await self.tickets.get(id)
        if ticket is None:
            raise cs.NotFound(id)
        try:
            proposal = await self.approvals.get(id)
        except cs.NotFound:
            proposal = None
        state = await self._state(id)
        return Details(
            ticket,
            proposal,
            state.get("outcome"),
            state.get("reason"),
            state.get("order", {}).get("items", []),
        )

    async def approve(self, id: str, version: int, email_body: str) -> None:
        if not email_body.strip():
            raise Invalid("The email cannot be empty.")
        current = await self.approvals.get(id)
        # The reviewer supplies text only. Recipient and refund arguments come from the proposal.
        edits = {
            index: {"body": email_body}
            for index, a in enumerate(current.actions)
            if a.kind == "send_email"
        }
        await self.approvals.approve(id, version=version, edits=edits, by="human")
        await self.advance(id)

    async def reject(self, id: str, version: int, reason: str) -> None:
        await self.approvals.reject(id, version=version, reason=reason)
        await self.advance(id)

    async def change_items(self, id: str, version: int, item_ids: list[int]) -> None:
        """Re-propose the refund for a different set of items, with a new amount and draft."""
        async with self._locks[id]:
            with trace.recording() as spans:
                try:
                    await self._change_items(id, version, item_ids)
                finally:
                    if spans:
                        await self.tickets.add_spans(id, spans)

    async def _change_items(self, id: str, version: int, item_ids: list[int]) -> None:
        current = await self.approvals.get(id)
        if current.status is not cs.Status.PENDING or current.version != version:
            raise cs.Conflict("proposal has changed, reload it")
        if not any(a.kind == "refund" for a in current.actions):
            raise Invalid("This proposal has no refund.")
        ids = sorted(set(item_ids))
        if not ids:
            raise Invalid("Select at least one item, or reject the proposal.")
        state = await self._state(id)
        async with shop_session(self.shop_db) as session:
            result = await call_tool(
                session,
                "check_return_eligibility",
                order_id=state["order_id"],
                item_ids=ids,
                customer_email=state["sender"],
                received_on=state["received_on"],
            )
        problem = result.get("error") or (
            result["reason"] if result["verdict"] != "eligible" else None
        )
        if problem:
            raise Invalid(f"The shop will not refund these items: {problem}")
        amount = result["amount_cents"]
        body, context = await compose(self.model, self.index, reply_facts(state, ids, amount))
        await self.approvals.revise(
            id,
            version=version,
            actions=build_actions(state, body, ids, amount),
            context=context,
        )


@asynccontextmanager
async def memory_operator(
    model: Model, index: Index, shop_db: Path, **kwargs: Any
) -> AsyncIterator[Operator]:
    yield Operator(
        model,
        index,
        shop_db,
        MemoryTicketStore(),
        Approvals(cs.MemoryStore()),
        InMemorySaver(),
        MemoryRulesStore(),
        **kwargs,
    )


@asynccontextmanager
async def postgres_operator(model: Model, shop_db: Path, url: str) -> AsyncIterator[Operator]:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    if pending := await asyncio.to_thread(migrate.unmigrated, url):
        raise RuntimeError(
            f"{pending} approvals are still in the old table. Run `aiop migrate` first."
        )
    store: cs.PostgresStore | None = None
    pool = AsyncConnectionPool(
        url,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    try:
        await pool.open(wait=True, timeout=5)
        tickets = PostgresTicketStore(pool)
        store = await asyncio.to_thread(cs.PostgresStore, url)
        checkpointer = AsyncPostgresSaver(pool)
        await tickets.setup()
        await checkpointer.setup()
        rules = PostgresRulesStore(pool)
        await rules.setup()
        index = PgVectorIndex(pool, OpenAIEmbedder())
        await index.sync(load_passages())
        yield Operator(model, index, shop_db, tickets, Approvals(store), checkpointer, rules)
    finally:
        if store is not None:
            store.close()
        await pool.close()


async def clear_database(url: str) -> None:
    import psycopg

    tables = [
        "tickets", "operator_rules", "countersign_proposals", "countersign_approvals", "checkpoints", "checkpoint_blobs", "checkpoint_writes",
    ]
    async with await psycopg.AsyncConnection.connect(url, connect_timeout=3) as conn:
        for table in tables:
            cursor = await conn.execute("SELECT to_regclass(%s)", (table,))
            if (await cursor.fetchone())[0] is not None:
                await conn.execute(f'TRUNCATE "{table}"')
