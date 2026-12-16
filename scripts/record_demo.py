"""Record real agent runs over tickets/ for the static demo (web/demo/recording.json).

Runs the actual API with in-memory stores and a throwaway shop database, so it needs
OPENAI_API_KEY (a few cents) but no Postgres, and touches nothing the app works with.

    uv run python scripts/record_demo.py
"""

import json
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi.testclient import TestClient

from aiop import evals
from aiop.agent.model import OpenAIModel
from aiop.api import create_app
from aiop.knowledge import MemoryIndex, OpenAIEmbedder, load_passages
from aiop.rules import Rules
from aiop.runner import memory_operator
from aiop.shop import seed

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web" / "demo" / "recording.json"


def main() -> None:
    load_dotenv(ROOT / ".env")
    with tempfile.TemporaryDirectory(prefix="aiop-demo-") as tmp:
        shop = Path(tmp) / "shop.db"
        seed.reset(shop)

        @asynccontextmanager
        async def factory():
            index = MemoryIndex(OpenAIEmbedder(), load_passages())
            async with memory_operator(OpenAIModel(), index, shop) as operator:
                yield operator

        with TestClient(create_app(factory), base_url="http://localhost") as client:
            client.post("/api/samples").raise_for_status()
            deadline = time.monotonic() + 300
            while True:
                tickets = client.get("/api/tickets").json()
                busy = sum(t["status"] == "processing" for t in tickets)
                print(f"{len(tickets) - busy}/{len(tickets)} processed", flush=True)
                if not busy:
                    break
                if time.monotonic() > deadline:
                    raise SystemExit("timed out")
                time.sleep(3)
            details = [client.get(f"/api/tickets/{t['id']}").json() for t in tickets]

    bad = [(d["sender"], d["status"], d["error"]) for d in details if d["status"] != "waiting"]
    if bad:
        raise SystemExit(f"not waiting for approval: {bad}")

    runs = [evals.load_run(r["id"]) for r in evals.list_runs() if not r["partial"]]
    OUT.write_text(
        json.dumps(
            {"tickets": details, "rules": Rules().model_dump(), "evals": runs},
            indent=1,
            ensure_ascii=False,
        )
        + "\n"
    )
    cost = sum(d["trace"]["cost_usd"] or 0 for d in details)
    print(f"saved {len(details)} tickets and {len(runs)} eval runs, ${cost:.4f}")


if __name__ == "__main__":
    main()
