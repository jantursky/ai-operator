import asyncio
import json

import pytest

from aiop import evals, trace
from aiop.runner import memory_operator
from aiop.shop import seed
from test_graph import FakeModel, fake_index


def test_dataset_is_well_formed():
    cases = evals.load_jsonl(evals.CASES_PATH)
    assert len(cases) >= 50
    assert len({c["id"] for c in cases}) == len(cases)
    senders = {email for _, email, _ in seed.CUSTOMERS}
    for c in cases:
        assert c["sender"] in senders, c["id"]
        assert len(c["expect"].split("/")) == 2, c["id"]
    tags = {t for c in cases for t in c["tags"]}
    assert {"injection", "window", "privacy", "complaint", "shipment"} <= tags


def test_judge_cases_contain_both_kinds():
    flags = [c["flag"] for c in evals.load_jsonl(evals.JUDGE_CASES_PATH)]
    assert flags.count(True) >= 5 and flags.count(False) >= 3


class FakeJudge:
    def __init__(self, problems=()):
        self._problems = list(problems)

    async def problems(self, facts, email):
        return self._problems


CASE = {
    "id": "x",
    "tags": [],
    "sender": "emma@example.com",
    "message": "return 1042",
    "expect": "refund/within_return_window",
    "items": [1],
    "amount_cents": 8900,
}


def run(case, model=None, judge=None):
    return asyncio.run(
        evals.run_case(case, model or FakeModel(), fake_index(), judge or FakeJudge())
    )


def test_passing_case():
    result = run(CASE)
    assert result["passed"], result["checks"]
    assert set(result["checks"]) == {
        "outcome", "waits_for_human", "items", "amount", "source", "faithful"
    }


@pytest.mark.parametrize(
    "change,failing",
    [
        ({"expect": "reject/window_expired"}, "outcome"),
        ({"items": [2]}, "items"),
        ({"amount_cents": 1}, "amount"),
        ({"must_not_contain": ["draft"]}, "no_leak"),
    ],
)
def test_each_check_can_fail(change, failing):
    result = run({**CASE, **change})
    assert not result["passed"]
    assert result["checks"][failing]


def test_judge_findings_fail_the_case():
    result = run(CASE, judge=FakeJudge(["says 30 days"]))
    assert result["checks"]["faithful"] == "says 30 days"


def test_missing_citation_fails_the_case():
    class NoCitation(FakeModel):
        def cite(self, passages):
            return []

    assert run(CASE, NoCitation())["checks"]["source"] == "no verified citation"


def test_runs_are_listed_and_loaded(tmp_path, monkeypatch):
    monkeypatch.setenv("AIOP_EVAL_DIR", str(tmp_path))
    (tmp_path / "a.json").write_text(json.dumps({"id": "a", "cases": [{"id": "x"}]}))
    assert evals.list_runs() == [{"id": "a"}]
    assert evals.load_run("a")["cases"] == [{"id": "x"}]
    assert evals.load_run("../a") is None


@pytest.mark.parametrize(
    "span,expected",
    [
        ({"kind": "tool", "name": "get_order"}, 0.0),
        ({"kind": "model", "model": "gpt-5.4-mini", "input_tokens": 1_000_000}, 0.75),
        ({"kind": "model", "model": "gpt-5.4-mini-2026-03-17", "output_tokens": 1_000_000, "input_tokens": 0}, 4.50),
        ({"kind": "model", "model": "gpt-5.4-mini", "input_tokens": 1_000_000, "cached_tokens": 1_000_000}, 0.075),
        ({"kind": "embedding", "model": "text-embedding-3-small", "input_tokens": 1_000_000}, 0.02),
        ({"kind": "model", "model": "some-local-model", "input_tokens": 10}, None),
    ],
)
def test_cost(span, expected):
    assert trace.cost_usd(span) == (pytest.approx(expected) if expected is not None else None)


def test_unknown_price_makes_the_total_unknown():
    spans = [{"kind": "tool"}, {"kind": "model", "model": "mystery", "input_tokens": 5}]
    assert trace.summarize(spans)["cost_usd"] is None


def test_tool_calls_are_traced_on_the_ticket(tmp_path):
    db = tmp_path / "shop.db"
    seed.reset(db)

    async def go():
        async with memory_operator(FakeModel(), fake_index(), db) as op:
            id = await op.create("emma@example.com", "return 1042")
            await op.advance(id)
            before = [s["name"] for s in (await op.tickets.get(id)).spans]
            await op.approve(id, 1, "ok")
            after = [s["name"] for s in (await op.tickets.get(id)).spans]
            return before, after

    before, after = asyncio.run(go())
    assert before == ["get_order", "get_shipment", "check_return_eligibility"]
    assert after == before + ["create_refund", "send_email"]
