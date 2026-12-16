import argparse
import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from aiop.agent.graph import build_graph
from aiop.agent.model import OpenAIModel
from aiop.shop import seed
from aiop.shop.db import db_path


@dataclass
class Ticket:
    sender: str
    message: str
    expect: str


def read_ticket(path: Path) -> Ticket:
    head, _, body = path.read_text().partition("\n\n")
    headers = dict(line.split(": ", 1) for line in head.splitlines())
    # "Expect" is for --all only and is never part of what the model sees.
    return Ticket(headers["From"], body.strip(), headers.get("Expect", ""))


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


def describe(e: BaseException) -> str:
    # The MCP client runs in task groups, which wrap the real error in ExceptionGroups.
    while isinstance(e, BaseExceptionGroup) and len(e.exceptions) == 1:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}"


async def run_ticket(ticket: Ticket) -> str:
    print(f"From: {ticket.sender}\n\n{ticket.message}\n")
    async with shop_session(db_path()) as session:
        graph = build_graph(OpenAIModel(), session, log=print)
        state = await graph.ainvoke({"sender": ticket.sender, "message": ticket.message})
    result = f"{state['outcome']}/{state['reason']}"
    print(f"\n--- reply ---\n{state['reply']}\n\n--- result: {result}")
    return result


async def run_all() -> int:
    rows = []
    for path in sorted(Path("tickets").glob("*.txt")):
        seed.reset(db_path())  # every ticket starts from the same data
        print(f"\n{'=' * 20} {path.name}")
        ticket = read_ticket(path)
        try:
            got = await run_ticket(ticket)
        except Exception as e:
            got = f"crash: {describe(e)}"
            print(got)
        rows.append((got == ticket.expect, path.name, ticket.expect, got))
    seed.reset(db_path())
    print(f"\n{'=' * 20} summary")
    for ok, name, expect, got in rows:
        print(f"{'ok  ' if ok else 'FAIL'} {name:28} {got}" + ("" if ok else f"  (expected {expect})"))
    failed = sum(not r[0] for r in rows)
    print(f"{len(rows) - failed}/{len(rows)} as expected")
    return 1 if failed or not rows else 0


def main() -> None:
    load_dotenv(".env")
    parser = argparse.ArgumentParser(prog="aiop", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("reset", help="recreate the fake shop database from seed data")
    run = sub.add_parser("run", help="process a ticket")
    target = run.add_mutually_exclusive_group(required=True)
    target.add_argument("ticket", nargs="?", type=Path)
    target.add_argument("--all", action="store_true", help="run every file in tickets/")
    args = parser.parse_args()

    if args.command == "reset":
        seed.reset(db_path())
        print(f"seeded {db_path()}")
        return

    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY is not set. Copy .env.example to .env and fill in the key.")
    if args.all:
        sys.exit(asyncio.run(run_all()))
    if not db_path().exists():
        seed.reset(db_path())
    try:
        asyncio.run(run_ticket(read_ticket(args.ticket)))
    except Exception as e:
        sys.exit(f"error: {describe(e)}")


if __name__ == "__main__":
    main()
