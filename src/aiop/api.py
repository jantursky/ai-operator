"""HTTP API for the operator UI. Meant to listen on 127.0.0.1 only; there is no login."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

import langgraph_countersign as cs
from aiop import evals, trace
from aiop.agent.model import OpenAIModel
from aiop.cli import read_ticket
from aiop.rules import Rules
from aiop.runner import Invalid, Operator, database_url, postgres_operator
from aiop.shop import seed
from aiop.shop.db import db_path
from aiop.tickets import TicketStatus

ROOT = Path(__file__).resolve().parents[2]

OperatorFactory = Callable[[], AbstractAsyncContextManager[Operator]]


class TicketSummary(BaseModel):
    id: str
    sender: str
    message: str
    received_on: date
    created_at: datetime
    status: TicketStatus


class ActionOut(BaseModel):
    kind: str
    payload: dict[str, Any]


class CitationOut(BaseModel):
    document: str
    heading: str
    quote: str


class ProposalOut(BaseModel):
    status: cs.Status
    version: int
    actions: list[ActionOut]
    citations: list[CitationOut]
    missing_source: bool
    approved_by: str | None
    reason: str | None
    error: str | None


class OrderItem(BaseModel):
    id: int
    name: str
    price_cents: int
    refunded: bool


class SpanOut(BaseModel):
    kind: str
    name: str
    model: str | None = None
    duration_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None
    error: str | None = None


class TraceOut(BaseModel):
    spans: list[SpanOut]
    input_tokens: int
    output_tokens: int
    cost_usd: float | None


class TicketDetails(TicketSummary):
    trace: TraceOut
    error: str | None
    steps: list[str]
    outcome: str | None
    outcome_reason: str | None
    order_items: list[OrderItem]
    proposal: ProposalOut | None


class Approve(BaseModel):
    version: int
    email_body: str


class Reject(BaseModel):
    version: int
    reason: str = ""


class ChangeItems(BaseModel):
    version: int
    item_ids: list[int]


def _default_factory() -> AbstractAsyncContextManager[Operator]:
    seed.ensure(db_path())
    return postgres_operator(OpenAIModel(), db_path(), database_url())


def create_app(factory: OperatorFactory = _default_factory) -> FastAPI:
    background: set[asyncio.Task[None]] = set()

    def spawn(coro: Any) -> None:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with factory() as operator:
            app.state.operator = operator
            spawn(operator.recover())
            try:
                yield
            finally:
                for task in list(background):
                    task.cancel()
                await asyncio.gather(*background, return_exceptions=True)

    app = FastAPI(title="AI operator", lifespan=lifespan)
    # Rejects DNS rebinding: a foreign domain resolving to 127.0.0.1.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def same_origin_writes(request: Request, call_next):
        origin = request.headers.get("origin")
        if (
            request.method not in ("GET", "HEAD")
            and origin is not None
            and urlsplit(origin).netloc != request.headers.get("host")
        ):
            return JSONResponse({"detail": "cross-origin request refused"}, 403)
        return await call_next(request)

    def error_handler(status: int):
        async def handle(_: Request, e: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(e)}, status)

        return handle

    app.add_exception_handler(cs.NotFound, error_handler(404))
    app.add_exception_handler(cs.Conflict, error_handler(409))
    app.add_exception_handler(cs.InvalidEdit, error_handler(422))
    app.add_exception_handler(Invalid, error_handler(422))

    def op() -> Operator:
        return app.state.operator

    async def details(id: str) -> TicketDetails:
        d = await op().details(id)
        t = d.ticket
        proposal = d.proposal and ProposalOut(
            status=d.proposal.status,
            version=d.proposal.version,
            actions=[ActionOut(kind=a.kind, payload=a.args) for a in d.proposal.actions],
            citations=d.proposal.context.get("citations", []),
            missing_source=d.proposal.context.get("missing_source", False),
            approved_by=d.proposal.decided_by,
            reason=d.proposal.reason,
            error=d.proposal.error,
        )
        return TicketDetails(
            id=t.id, sender=t.sender, message=t.message, received_on=t.received_on,
            created_at=t.created_at, status=t.status, error=t.error, steps=t.steps,
            outcome=d.outcome, outcome_reason=d.reason, order_items=d.order_items,
            proposal=proposal,
            trace=TraceOut(
                spans=[SpanOut(**s, cost_usd=trace.cost_usd(s)) for s in t.spans],
                **trace.summarize(t.spans),
            ),
        )

    @app.get("/api/tickets")
    async def list_tickets() -> list[TicketSummary]:
        return [
            TicketSummary(
                id=t.id, sender=t.sender, message=t.message, received_on=t.received_on,
                created_at=t.created_at, status=t.status,
            )
            for t in await op().tickets.list()
        ]

    @app.post("/api/samples", status_code=202)
    async def load_samples() -> list[str]:
        ids = []
        for path in sorted((ROOT / "tickets").glob("*.txt"), reverse=True):
            sample = read_ticket(path)
            ids.append(await op().create(sample.sender, sample.message))
        for id in reversed(ids):
            spawn(op().advance(id))
        return ids

    @app.get("/api/tickets/{id}")
    async def get_ticket(id: str) -> TicketDetails:
        return await details(id)

    @app.post("/api/tickets/{id}/approve")
    async def approve(id: str, body: Approve) -> TicketDetails:
        await op().approve(id, body.version, body.email_body)
        return await details(id)

    @app.post("/api/tickets/{id}/reject")
    async def reject(id: str, body: Reject) -> TicketDetails:
        await op().reject(id, body.version, body.reason)
        return await details(id)

    @app.post("/api/tickets/{id}/items")
    async def change_items(id: str, body: ChangeItems) -> TicketDetails:
        await op().change_items(id, body.version, body.item_ids)
        return await details(id)

    @app.post("/api/tickets/{id}/retry")
    async def retry(id: str) -> TicketDetails:
        await op().advance(id)
        return await details(id)

    @app.get("/api/rules")
    async def get_rules() -> Rules:
        return await op().rules.get()

    @app.put("/api/rules")
    async def set_rules(rules: Rules) -> Rules:
        await op().rules.set(rules)
        return rules

    @app.get("/api/evals")
    async def list_evals() -> list[dict[str, Any]]:
        return evals.list_runs()

    @app.get("/api/evals/{run_id}")
    async def get_eval(run_id: str) -> dict[str, Any]:
        run = evals.load_run(run_id)
        if run is None:
            raise cs.NotFound(run_id)
        return run

    dist = ROOT / "web" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
