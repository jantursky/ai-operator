"""Human approval for side effects.

Code proposes a list of actions, a human approves or rejects it, and only the exact
content that was approved can be executed. This package knows nothing about who
proposes the actions or what they do.
"""

import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol


# How long one worker owns an execution without finishing an action.
LEASE_SECONDS = 300


class Status(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTING = "executing"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True)
class Action:
    kind: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class Proposal:
    id: str
    actions: tuple[Action, ...]
    status: Status = Status.PENDING
    version: int = 1
    approved_digest: str | None = None
    approved_by: str | None = None  # who or what approved it, as given to approve()
    reason: str | None = None  # why it was rejected
    error: str | None = None  # why execution failed
    results: tuple[Any, ...] = field(default=())  # one entry per completed action
    # Shown to the reviewer (evidence, sources, notes). Never executed, not part of the digest.
    context: dict[str, Any] = field(default_factory=dict)
    # Unix time until which a worker owns the execution. None when nobody is running it.
    lease_until: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Proposal":
        return cls(
            **{
                **data,
                "status": Status(data["status"]),
                "actions": tuple(Action(**a) for a in data["actions"]),
                "results": tuple(data["results"]),
            }
        )


class CountersignError(Exception):
    pass


class NotFound(CountersignError):
    pass


class Conflict(CountersignError):
    """The proposal is not in the state, or at the version, the caller expected."""


class Busy(Conflict):
    """Another worker is executing the proposal right now."""


class Tampered(CountersignError):
    """Stored actions no longer match what was approved."""


class Refused(Exception):
    """Raised by a handler when an action cannot be performed and retrying will not help."""


class Store(Protocol):
    async def insert(self, proposal: Proposal) -> Proposal:
        """Store the proposal unless its id exists. Return whatever is stored under the id."""
        ...

    async def get(self, id: str) -> Proposal | None: ...

    async def replace(self, expected: Proposal, new: Proposal) -> bool:
        """Atomically store `new` if the stored version and status still equal `expected`'s."""
        ...


# Called with the action payload and a key that is stable across retries.
Handler = Callable[[dict[str, Any], str], Awaitable[Any]]


def digest(actions: Sequence[Action]) -> str:
    canonical = json.dumps([asdict(a) for a in actions], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class Countersign:
    def __init__(self, store: Store) -> None:
        self._store = store

    async def get(self, id: str) -> Proposal:
        proposal = await self._store.get(id)
        if proposal is None:
            raise NotFound(id)
        return proposal

    async def propose(
        self, id: str, actions: Sequence[Action], context: Mapping[str, Any] | None = None
    ) -> Proposal:
        """Create a pending proposal. Calling again with the same id returns the existing one."""
        if not actions:
            raise ValueError("a proposal needs at least one action")
        return await self._store.insert(
            Proposal(id=id, actions=tuple(actions), context=dict(context or {}))
        )

    async def revise(
        self,
        id: str,
        *,
        version: int,
        actions: Sequence[Action],
        context: Mapping[str, Any] | None = None,
    ) -> Proposal:
        """Replace the actions of a pending proposal. It stays pending, at a new version."""
        if not actions:
            raise ValueError("a proposal needs at least one action")
        current = await self._pending(id, version)
        return await self._save(
            current,
            replace(
                current,
                actions=tuple(actions),
                context=current.context if context is None else dict(context),
                version=version + 1,
            ),
        )

    async def approve(
        self,
        id: str,
        *,
        version: int,
        edited: Sequence[Action] | None = None,
        by: str | None = None,
    ) -> Proposal:
        """Approve what the reviewer saw at `version`, optionally with their edits applied."""
        current = await self._pending(id, version)
        actions = current.actions if edited is None else tuple(edited)
        if not actions:
            raise ValueError("a proposal needs at least one action")
        return await self._save(
            current,
            replace(
                current,
                actions=actions,
                status=Status.APPROVED,
                version=version + 1,
                approved_digest=digest(actions),
                approved_by=by,
            ),
        )

    async def reject(self, id: str, *, version: int, reason: str = "") -> Proposal:
        current = await self._pending(id, version)
        return await self._save(
            current,
            replace(current, status=Status.REJECTED, version=version + 1, reason=reason),
        )

    async def execute(self, id: str, handlers: Mapping[str, Handler]) -> Proposal:
        """Run the approved actions in order.

        A handler raising `Refused` ends the proposal as failed and skips the remaining
        actions. Any other exception propagates and leaves the proposal executing, so
        calling `execute` again resumes at the first unfinished action. An action can
        therefore run more than once after a crash: handlers must be idempotent by key.

        Only one caller runs a proposal at a time, others get `Busy`. If the process dies
        without releasing its lease, the proposal can be taken over after `LEASE_SECONDS`.
        """
        current = await self.get(id)
        if current.status in (Status.DONE, Status.FAILED):
            return current
        if current.status not in (Status.APPROVED, Status.EXECUTING):
            raise Conflict(f"cannot execute a {current.status} proposal")
        if digest(current.actions) != current.approved_digest:
            raise Tampered(id)
        missing = {a.kind for a in current.actions} - handlers.keys()
        if missing:
            raise ValueError(f"no handler for: {', '.join(sorted(missing))}")

        if current.lease_until is not None and current.lease_until > time.time():
            raise Busy(f"proposal {id} is already being executed")

        # The version bump makes the claim atomic: of two callers that read the same
        # proposal, only one can save it.
        current = await self._save(
            current,
            replace(
                current,
                status=Status.EXECUTING,
                version=current.version + 1,
                lease_until=time.time() + LEASE_SECONDS,
            ),
        )

        for index in range(len(current.results), len(current.actions)):
            action = current.actions[index]
            try:
                result = await handlers[action.kind](action.payload, f"{id}:{index}")
            except Refused as e:
                return await self._save(
                    current,
                    replace(
                        current,
                        status=Status.FAILED,
                        version=current.version + 1,
                        error=f"{action.kind}: {e}",
                        lease_until=None,
                    ),
                )
            except BaseException:
                await self._release(current)
                raise
            current = await self._save(
                current,
                replace(
                    current,
                    results=(*current.results, result),
                    version=current.version + 1,
                    lease_until=time.time() + LEASE_SECONDS,
                ),
            )

        return await self._save(
            current,
            replace(current, status=Status.DONE, version=current.version + 1, lease_until=None),
        )

    async def _release(self, current: Proposal) -> None:
        # If the lease was already taken over, the save is refused and there is nothing to do.
        await self._store.replace(
            current, replace(current, version=current.version + 1, lease_until=None)
        )

    async def _pending(self, id: str, version: int) -> Proposal:
        current = await self.get(id)
        if current.status is not Status.PENDING:
            raise Conflict(f"proposal is already {current.status}")
        if current.version != version:
            raise Conflict(f"proposal is at version {current.version}, not {version}")
        return current

    async def _save(self, expected: Proposal, new: Proposal) -> Proposal:
        if not await self._store.replace(expected, new):
            raise Conflict("proposal was changed concurrently")
        return new
