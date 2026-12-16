"""Runs against the in-memory store always, and against Postgres when it is reachable."""

import ast
import asyncio
import os
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from psycopg_pool import AsyncConnectionPool

import countersign as cs

DSN = os.environ.get("AIOP_TEST_DATABASE_URL", "postgresql://aiop:aiop@127.0.0.1:5433/aiop")


@pytest.fixture(params=["memory", "postgres"])
def run(request):
    """Run an async scenario that receives (Countersign, Store)."""

    def runner(scenario):
        async def go():
            if request.param == "memory":
                store = cs.MemoryStore()
                return await scenario(cs.Countersign(store), store)
            pool = AsyncConnectionPool(DSN, open=False)
            try:
                await pool.open(wait=True, timeout=2)
            except Exception:
                await pool.close()
                pytest.skip("Postgres is not running")
            try:
                store = cs.PostgresStore(pool)
                await store.setup()
                return await scenario(cs.Countersign(store), store)
            finally:
                await pool.close()

        return asyncio.run(go())

    return runner


def pid():
    return f"test-{uuid.uuid4()}"


ACTIONS = [cs.Action("pay", {"amount": 10}), cs.Action("notify", {"text": "paid"})]


def recorder(fail=None):
    calls = []

    def handler(kind):
        async def run(payload, key):
            calls.append((kind, payload, key))
            if fail and kind in fail:
                raise fail.pop(kind)
            return {"did": kind}

        return run

    return calls, {"pay": handler("pay"), "notify": handler("notify")}


@pytest.mark.parametrize("decision", ["none", "reject"])
def test_nothing_runs_without_approval(run, decision):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS)
        if decision == "reject":
            await c.reject(id, version=1, reason="no")
        calls, handlers = recorder()
        with pytest.raises(cs.Conflict):
            await c.execute(id, handlers)
        assert calls == []

    run(scenario)


def test_approve_and_execute_in_order(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS)
        await c.approve(id, version=1)
        calls, handlers = recorder()
        result = await c.execute(id, handlers)
        assert result.status is cs.Status.DONE
        assert calls == [
            ("pay", {"amount": 10}, f"{id}:0"),
            ("notify", {"text": "paid"}, f"{id}:1"),
        ]
        await c.execute(id, handlers)
        assert len(calls) == 2

    run(scenario)


def test_propose_is_idempotent(run):
    async def scenario(c, _):
        id = pid()
        first = await c.propose(id, ACTIONS)
        assert await c.propose(id, [cs.Action("pay", {"amount": 999})]) == first

    run(scenario)


def test_context_is_kept_for_the_reviewer(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS, context={"source": "a"})
        assert (await c.get(id)).context == {"source": "a"}
        await c.revise(id, version=1, actions=ACTIONS, context={"source": "b"})
        approved = await c.approve(id, version=2)
        assert approved.context == {"source": "b"}

    run(scenario)


def test_edits_are_what_gets_executed(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS)
        await c.approve(id, version=1, edited=[cs.Action("notify", {"text": "edited"})])
        calls, handlers = recorder()
        await c.execute(id, handlers)
        assert [(k, p) for k, p, _ in calls] == [("notify", {"text": "edited"})]

    run(scenario)


def test_stale_version_cannot_approve(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS)
        revised = await c.revise(id, version=1, actions=[cs.Action("pay", {"amount": 5})])
        assert revised.version == 2
        with pytest.raises(cs.Conflict):
            await c.approve(id, version=1)

    run(scenario)


def test_only_one_of_two_simultaneous_decisions_wins(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS)
        results = await asyncio.gather(
            c.approve(id, version=1), c.reject(id, version=1), return_exceptions=True
        )
        assert sum(isinstance(r, cs.Proposal) for r in results) == 1
        assert sum(isinstance(r, cs.Conflict) for r in results) == 1

    run(scenario)


def test_changed_content_is_not_executed(run):
    async def scenario(c, store):
        id = pid()
        await c.propose(id, ACTIONS)
        approved = await c.approve(id, version=1)
        changed = replace(approved, actions=(cs.Action("pay", {"amount": 5000}),))
        assert await store.replace(approved, changed)
        calls, handlers = recorder()
        with pytest.raises(cs.Tampered):
            await c.execute(id, handlers)
        assert calls == []

    run(scenario)


def test_refusal_skips_the_rest(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS)
        await c.approve(id, version=1)
        calls, handlers = recorder(fail={"pay": cs.Refused("no funds")})
        result = await c.execute(id, handlers)
        assert (result.status, result.error) == (cs.Status.FAILED, "pay: no funds")
        assert [k for k, _, _ in calls] == ["pay"]

    run(scenario)


def test_crash_resumes_at_the_unfinished_action(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS)
        await c.approve(id, version=1)
        calls, handlers = recorder(fail={"notify": ConnectionError("down")})
        with pytest.raises(ConnectionError):
            await c.execute(id, handlers)
        assert (await c.get(id)).status is cs.Status.EXECUTING
        assert (await c.execute(id, handlers)).status is cs.Status.DONE
        assert [k for k, _, _ in calls] == ["pay", "notify", "notify"]

    run(scenario)


def test_package_is_self_contained():
    """countersign will become its own library: no app, shop or agent framework imports."""
    allowed = sys.stdlib_module_names | {"psycopg", "psycopg_pool"}
    for file in Path(cs.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in allowed, f"{file.name} imports {name}"


def test_overlapping_execute_does_not_run_an_action_twice(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS[:1])
        await c.approve(id, version=1)
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def pay(payload, key):
            calls.append(key)
            started.set()
            await release.wait()
            return {"did": "pay"}

        first = asyncio.create_task(c.execute(id, {"pay": pay}))
        await started.wait()
        second = asyncio.create_task(c.execute(id, {"pay": pay}))
        await asyncio.wait([second], timeout=1)
        release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert calls == [f"{id}:0"]
        assert results[0].status is cs.Status.DONE
        assert isinstance(results[1], cs.Busy)

    run(scenario)


def test_an_expired_lease_can_be_taken_over(run):
    async def scenario(c, store):
        id = pid()
        await c.propose(id, ACTIONS)
        approved = await c.approve(id, version=1)
        abandoned = replace(approved, status=cs.Status.EXECUTING, lease_until=time.time() - 1)
        assert await store.replace(approved, abandoned)
        calls, handlers = recorder()
        assert (await c.execute(id, handlers)).status is cs.Status.DONE
        assert [k for k, _, _ in calls] == ["pay", "notify"]

    run(scenario)


def test_a_cancelled_execute_releases_its_lease(run):
    async def scenario(c, _):
        id = pid()
        await c.propose(id, ACTIONS[:1])
        await c.approve(id, version=1)
        started = asyncio.Event()

        async def hang(payload, key):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(c.execute(id, {"pay": hang}))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await c.get(id)).lease_until is None
        _, handlers = recorder()
        assert (await c.execute(id, handlers)).status is cs.Status.DONE

    run(scenario)
