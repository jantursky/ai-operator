import argparse
import asyncio
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from aiop.agent.model import OpenAIModel
from aiop.knowledge import Index, MemoryIndex, OpenAIEmbedder, load_passages
from aiop.migrate import MigrationError, migrate
from aiop.runner import clear_database, database_url, describe, memory_operator
from aiop.shop import seed
from aiop.shop.db import db_path
from aiop.tickets import TicketStatus


@dataclass
class Sample:
    sender: str
    message: str
    expect: str


def read_ticket(path: Path) -> Sample:
    head, _, body = path.read_text().partition("\n\n")
    headers = dict(line.split(": ", 1) for line in head.splitlines())
    # "Expect" is for --all only and is never part of what the model sees.
    return Sample(headers["From"], body.strip(), headers.get("Expect", ""))


async def run_ticket(sample: Sample, index: Index) -> str:
    """Process one ticket in the terminal, approving the proposal automatically.

    Uses a throwaway shop database, so it never touches what the UI is working with.
    """
    print(f"From: {sample.sender}\n\n{sample.message}\n")
    with tempfile.TemporaryDirectory(prefix="aiop-") as tmp:
        shop = Path(tmp) / "shop.db"
        seed.reset(shop)
        async with memory_operator(OpenAIModel(), index, shop, echo=print) as op:
            id = await op.create(sample.sender, sample.message)
            await op.advance(id)
            details = await op.details(id)
            if details.ticket.status is not TicketStatus.WAITING:
                raise RuntimeError(details.ticket.error)
            proposal = details.proposal
            body = proposal.actions[-1].args["body"]
            if proposal.context.get("missing_source"):
                raise RuntimeError("no verified source for the reply, an operator has to write it")
            print(f"\n--- reply ---\n{body}\n\n--- auto-approved")
            await op.approve(id, proposal.version, body)
            details = await op.details(id)
            if details.ticket.status is not TicketStatus.DONE:
                raise RuntimeError(details.ticket.error or details.proposal.error)
    result = f"{details.outcome}/{details.reason}"
    print(f"--- result: {result}")
    return result


async def run_all() -> int:
    index = MemoryIndex(OpenAIEmbedder(), load_passages())
    rows = []
    for path in sorted(Path("tickets").glob("*.txt")):
        print(f"\n{'=' * 20} {path.name}")
        sample = read_ticket(path)
        try:
            got = await run_ticket(sample, index)
        except Exception as e:
            got = f"crash: {describe(e)}"
            print(got)
        rows.append((got == sample.expect, path.name, sample.expect, got))
    print(f"\n{'=' * 20} summary")
    for ok, name, expect, got in rows:
        print(f"{'ok  ' if ok else 'FAIL'} {name:28} {got}" + ("" if ok else f"  (expected {expect})"))
    failed = sum(not r[0] for r in rows)
    print(f"{len(rows) - failed}/{len(rows)} as expected")
    return 1 if failed or not rows else 0


def reset() -> None:
    seed.reset(db_path())
    print(f"seeded {db_path()}")
    try:
        asyncio.run(clear_database(database_url()))
        print("cleared tickets and approvals in Postgres")
    except Exception as e:
        print(f"Postgres not cleared ({describe(e)})")


def migrate_approvals() -> int:
    try:
        count = migrate(database_url())
    except MigrationError as e:
        print(e)
        return 1
    print(f"copied {count} approvals")
    return 0


def main() -> None:
    load_dotenv(".env")
    parser = argparse.ArgumentParser(prog="aiop")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("reset", help="reseed the fake shop and delete all tickets and approvals")
    sub.add_parser("migrate", help="copy approvals from the pre-langgraph-countersign table")
    serve = sub.add_parser("serve", help="start the operator UI")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to listen on; there is no login, so keep it local (Docker needs 0.0.0.0)",
    )
    run = sub.add_parser("run", help="process a ticket in the terminal, with automatic approval")
    target = run.add_mutually_exclusive_group(required=True)
    target.add_argument("ticket", nargs="?", type=Path)
    target.add_argument("--all", action="store_true", help="run every file in tickets/")
    ev = sub.add_parser("eval", help="score the agent against the tickets in evals/cases.jsonl")
    ev.add_argument("--model", help="model to evaluate (default: AIOP_MODEL)")
    ev.add_argument("--label", default="", help="name for this run, shown in the UI")
    ev.add_argument("--only", default="", help="run only cases whose id or tags contain this")
    args = parser.parse_args()

    if args.command == "migrate":
        raise SystemExit(migrate_approvals())
    if args.command == "reset":
        reset()
        return

    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY is not set. Copy .env.example to .env and fill in the key.")

    if args.command == "eval":
        from aiop import evals

        sys.exit(asyncio.run(evals.main(args.model, args.label, args.only)))

    if args.command == "serve":
        import uvicorn

        from aiop.api import create_app

        print(f"Operator UI: http://127.0.0.1:{args.port}")
        uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
        return

    if args.all:
        sys.exit(asyncio.run(run_all()))
    try:
        index = MemoryIndex(OpenAIEmbedder(), load_passages())
        asyncio.run(run_ticket(read_ticket(args.ticket), index))
    except Exception as e:
        sys.exit(f"error: {describe(e)}")


if __name__ == "__main__":
    main()
