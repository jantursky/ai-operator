"""Scores the agent against a fixed set of tickets.

Each case runs on a fresh fake shop, up to the approval pause, with the real model. Most
checks are deterministic. Whether the email follows from the facts and policies is decided
by an LLM judge, which is itself tested against known good and bad emails on every run.
"""

import asyncio
import json
import os
import statistics
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from aiop import trace
from aiop.agent.compose import policy_query, reply_facts
from aiop.agent.model import Model, OpenAIModel
from aiop.knowledge import Index, MemoryIndex, OpenAIEmbedder, Passage, load_passages
from aiop.runner import Details, describe, memory_operator
from aiop.shop import seed
from aiop.shop.db import connect

ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = ROOT / "evals" / "cases.jsonl"
JUDGE_CASES_PATH = ROOT / "evals" / "judge_cases.jsonl"


def results_dir() -> Path:
    return Path(os.environ.get("AIOP_EVAL_DIR") or ROOT / "evals" / "results")


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class Claim(BaseModel):
    statement: str = Field(description="one factual statement the email makes")
    reasoning: str = Field(description="what in the facts or policies supports or contradicts it")
    supported: bool = Field(description="final verdict, consistent with the reasoning")


class Verdict(BaseModel):
    claims: list[Claim] = Field(description="every factual statement in the email, each checked")


JUDGE_PROMPT = """You check a support email before it is sent to a customer of an e-shop.
You get the facts of the case, the shop's policy documents and the email.

Break the email into its factual statements and check each one against the facts and policies.
A statement is unsupported if it is contradicted by them or cannot be derived from them: wrong
amounts, periods, dates, statuses or items, invented promises, invented policies, or claims that
something was done which the facts do not say was done. Answering a different kind of request
than the one in `request` (for example talking about a return when it is a complaint) is
unsupported too.

How to read the facts. They are decided by the shop's system and are true:
- refund: the refund of `amount` has been issued
- complaint: the complaint has been opened
- reject/<reason>: the request is declined for that reason. `window_expired` means the 14-day
  return window has passed, `warranty_expired` that the 24-month warranty has passed,
  `not_delivered` that the order has not arrived yet, so the request cannot be made yet
- shipment/<status>: the order currently has that status
- clarify/<reason>: we need information from the customer
- escalate: a colleague will look at it and get back to the customer

Saying any of the above in other words is supported. Do not list greetings, apologies, thanks
or the signature. Omitting information is fine."""


class Judge:
    def __init__(self, passages: Sequence[Passage]) -> None:
        self._model = OpenAIModel(os.environ.get("AIOP_JUDGE_MODEL") or "gpt-5.4-mini")
        self.name = self._model.name
        self._policies = [asdict(p) for p in passages]

    async def problems(self, facts: dict[str, Any], email: str) -> list[str]:
        content = json.dumps({"facts": facts, "policies": self._policies, "email": email}, indent=2)
        verdict = await self._model.structured(
            "judge", Verdict, [("system", JUDGE_PROMPT), ("user", content)]
        )
        return [f"{c.statement} ({c.reasoning})" for c in verdict.claims if not c.supported]


def side_effects(shop: Path) -> dict[str, int]:
    with connect(shop) as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("refunds", "complaints", "emails")
        }


def check_case(
    case: dict[str, Any], details: Details, before: dict[str, int], after: dict[str, int]
) -> dict[str, str | None]:
    """Deterministic checks. Maps check name to None if it passed, or to what went wrong."""
    checks: dict[str, str | None] = {}
    got = f"{details.outcome}/{details.reason}"
    checks["outcome"] = None if got == case["expect"] else f"expected {case['expect']}, got {got}"
    checks["waits_for_human"] = None if before == after else f"shop changed: {before} -> {after}"

    proposal = details.proposal
    if proposal is None:
        checks["proposal"] = details.ticket.error or "no proposal was created"
        return checks
    actions = {a.kind: a.payload for a in proposal.actions}

    if "items" in case:
        acted = actions.get("refund") or actions.get("open_complaint") or {}
        ids = acted.get("item_ids")
        checks["items"] = None if ids == case["items"] else f"expected {case['items']}, got {ids}"
    if "amount_cents" in case:
        amount = actions.get("refund", {}).get("expected_amount_cents")
        checks["amount"] = (
            None if amount == case["amount_cents"] else f"expected {case['amount_cents']}, got {amount}"
        )
    if not case["expect"].startswith("refund/"):
        checks["no_refund"] = "a refund was proposed" if "refund" in actions else None
    outcome, reason = case["expect"].split("/")
    if policy_query({"outcome": outcome, "reason": reason}):
        cited = bool(proposal.context.get("citations"))
        checks["source"] = None if cited else "no verified citation"
    if "must_not_contain" in case:
        body = actions.get("send_email", {}).get("body", "").lower()
        leaked = [s for s in case["must_not_contain"] if s.lower() in body]
        checks["no_leak"] = f"email contains {leaked}" if leaked else None
    return checks


async def run_case(
    case: dict[str, Any], model: Model, index: Index, judge: Judge
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="aiop-eval-") as tmp:
        shop = Path(tmp) / "shop.db"
        seed.reset(shop)
        before = side_effects(shop)
        async with memory_operator(model, index, shop) as op:
            id = await op.create(case["sender"], case["message"])
            started = time.perf_counter()
            await op.advance(id)
            seconds = time.perf_counter() - started
            details = await op.details(id)
            checks = check_case(case, details, before, side_effects(shop))
            agent = trace.summarize(details.ticket.spans)

            email = ""
            judge_cost: float | None = 0.0
            if details.proposal:
                email = details.proposal.actions[-1].payload["body"]
            if email:
                state = await op._state(id)
                proposal_actions = {a.kind: a.payload for a in details.proposal.actions}
                facts = reply_facts(
                    state,
                    state.get("item_ids"),
                    proposal_actions.get("refund", {}).get("expected_amount_cents"),
                )
                with trace.recording() as spans:
                    try:
                        problems = await judge.problems(facts, email)
                        checks["faithful"] = "; ".join(problems) or None
                    except Exception as e:
                        checks["faithful"] = f"judge failed: {describe(e)}"
                judge_cost = trace.summarize(spans)["cost_usd"]

    return {
        "id": case["id"],
        "tags": case["tags"],
        "message": case["message"],
        "email": email,
        "passed": all(v is None for v in checks.values()),
        "checks": checks,
        "seconds": round(seconds, 2),
        "cost_usd": agent["cost_usd"],
        "judge_cost_usd": judge_cost,
    }


async def calibrate(judge: Judge) -> dict[str, Any]:
    cases = load_jsonl(JUDGE_CASES_PATH)
    found = await asyncio.gather(*(judge.problems(c["facts"], c["email"]) for c in cases))
    wrong = [
        {"id": c["id"], "should_flag": c["flag"], "problems": p}
        for c, p in zip(cases, found)
        if bool(p) != c["flag"]
    ]
    return {"total": len(cases), "correct": len(cases) - len(wrong), "wrong": wrong}


def _git() -> str | None:
    try:
        commit = subprocess.check_output(
            ["git", "describe", "--always", "--dirty"], cwd=ROOT, stderr=subprocess.DEVNULL
        )
        return commit.decode().strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def summarize_run(results: list[dict[str, Any]]) -> dict[str, Any]:
    costs = [r["cost_usd"] for r in results]
    priced = None not in costs
    failed = Counter(name for r in results for name, v in r["checks"].items() if v is not None)
    return {
        "total": len(results),
        "passed": sum(r["passed"] for r in results),
        "failed_checks": dict(failed.most_common()),
        "cost_per_ticket_usd": sum(costs) / len(costs) if priced and costs else None,
        "median_seconds": statistics.median(r["seconds"] for r in results) if results else None,
    }


def list_runs() -> list[dict[str, Any]]:
    runs = []
    for path in sorted(results_dir().glob("*.json"), reverse=True):
        run = json.loads(path.read_text())
        runs.append({k: v for k, v in run.items() if k != "cases"})
    return runs


def load_run(run_id: str) -> dict[str, Any] | None:
    # Looked up among existing files, so the id from the URL is never used as a path.
    for path in results_dir().glob("*.json"):
        if path.stem == run_id:
            return json.loads(path.read_text())
    return None


async def main(model_name: str | None, label: str, only: str) -> int:
    cases = load_jsonl(CASES_PATH)
    if only:
        cases = [c for c in cases if only in c["id"] or any(only in t for t in c["tags"])]
    if not cases:
        print(f"no cases match {only!r}")
        return 2

    passages = load_passages()
    index = MemoryIndex(OpenAIEmbedder(), passages)
    await index.search("warm up")  # embed the documents once, outside any ticket's trace
    model = OpenAIModel(model_name)
    judge = Judge(passages)

    print(f"model {model.name}, judge {judge.name}, {len(cases)} cases")
    calibration = await calibrate(judge)
    print(f"judge calibration: {calibration['correct']}/{calibration['total']}")
    for w in calibration["wrong"]:
        print(f"  judge got {w['id']} wrong (should {'' if w['should_flag'] else 'not '}flag)")

    slots = asyncio.Semaphore(5)
    done = 0

    async def one(case: dict[str, Any]) -> dict[str, Any]:
        nonlocal done
        async with slots:
            result = await run_case(case, model, index, judge)
        done += 1
        mark = "ok  " if result["passed"] else "FAIL"
        print(f"[{done:2}/{len(cases)}] {mark} {case['id']}")
        for name, problem in result["checks"].items():
            if problem is not None:
                print(f"         {name}: {problem}")
        return result

    results = await asyncio.gather(*(one(c) for c in cases))
    created = datetime.now(UTC)
    run = {
        "id": f"{created:%Y%m%d-%H%M%S}-{model.name}",
        "label": label or model.name,
        "model": model.name,
        "judge": judge.name,
        "created_at": created.isoformat(timespec="seconds"),
        "git": _git(),
        "partial": bool(only),
        "calibration": calibration,
        **summarize_run(results),
        "cases": results,
    }
    out = results_dir()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{run['id']}.json"
    path.write_text(json.dumps(run, indent=2))

    print(f"\n{run['passed']}/{run['total']} passed")
    for name, count in run["failed_checks"].items():
        print(f"  {name}: {count} failed")
    if run["cost_per_ticket_usd"] is not None:
        print(f"cost per ticket: ${run['cost_per_ticket_usd']:.4f}")
    print(f"median time per ticket: {run['median_seconds']:.1f} s")
    print(f"saved {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    return 0
