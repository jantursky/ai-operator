"""Human approval of the agent's side effects, on top of langgraph-countersign.

The library's stores are synchronous, so store access runs in a worker thread.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

import langgraph_countersign as cs
from pydantic import BaseModel, ConfigDict

# Called with the action arguments and a key that is stable across retries.
Handler = Callable[[dict[str, Any], str], Awaitable[Any]]


class EmailArgs(BaseModel):
    """What a reviewer's edit of `send_email` is validated against."""

    model_config = ConfigDict(extra="allow")

    body: str


class Approvals:
    def __init__(self, store: cs.Store) -> None:
        self._engine = cs.Countersign(store)
        self._engine.register("send_email", EmailArgs)

    async def get(self, id: str) -> cs.Approval:
        return await asyncio.to_thread(self._engine.get, id)

    async def propose(
        self, id: str, actions: Sequence[cs.Action], *, title: str, context: Mapping[str, Any]
    ) -> cs.Approval:
        return await asyncio.to_thread(
            self._engine.propose, id, actions, title=title, context=context
        )

    async def revise(
        self, id: str, *, version: int, actions: Sequence[cs.Action], context: Mapping[str, Any]
    ) -> cs.Approval:
        return await asyncio.to_thread(
            self._engine.revise, id, version=version, actions=actions, context=context
        )

    async def approve(
        self,
        id: str,
        *,
        version: int,
        by: str,
        edits: Mapping[int, Mapping[str, Any]] | None = None,
    ) -> cs.Approval:
        return await asyncio.to_thread(
            self._engine.approve, id, version=version, by=by, edits=edits
        )

    async def reject(self, id: str, *, version: int, reason: str) -> cs.Approval:
        return await asyncio.to_thread(self._engine.reject, id, version=version, reason=reason)

    async def execute(self, id: str, handlers: Mapping[str, Handler]) -> cs.Approval:
        return await self._engine.aexecute(id, handlers)
