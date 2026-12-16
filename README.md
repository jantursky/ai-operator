<p align="center">
  <img src=".github/assets/banner.svg" alt="AI operator: ai does the work. you approve." width="420">
</p>

# AI operator

A customer support agent for an online shop. It reads the ticket, looks up the order, checks the shop's policies, prepares the refund and writes the reply. Then it stops. No money moves and no email goes out until a person approves, edits or rejects the proposal, unless you have allowed that kind of action to run on its own.

![A ticket waiting for approval: the customer's message, the proposed €89 refund and the drafted reply](.github/assets/screenshots/approval.png)

**[Try the live demo](https://ai-operator-navy.vercel.app)** (recorded runs, no API key), [watch the one-minute walkthrough](.github/assets/demo.mp4), or [run the demo locally](#demo-without-an-api-key).

## What it does

- **Returns, warranty complaints and "where is my parcel".** Anything else is handed to a colleague.
- **Human in the loop.** The run pauses on a LangGraph interrupt, checkpointed in Postgres, so a waiting ticket survives a restart. You can edit the reply, change which items are refunded, approve or reject.
- **Answers with sources.** Policy claims are backed by quotes retrieved from the shop's documents (pgvector) and checked verbatim against them. If no source is found, the agent leaves the reply to you.
- **Trace and cost per ticket.** Every model call and MCP tool call, with duration, tokens and price. A typical ticket costs about $0.0015 on `gpt-5.4-mini`.
- **Rules.** Choose per action what may run without approval, for example refunds up to €50. Everything needs approval by default.
- **Evals.** 55 test tickets, including late returns, other people's orders and prompt injection, with a side-by-side comparison of runs.

![Sources quoted from the terms and the trace of the run, with tokens and cost per call](.github/assets/screenshots/trace.png)

## Run it

You need Docker and an OpenAI API key.

```sh
cp .env.example .env   # fill in OPENAI_API_KEY
docker compose up
```

Open http://127.0.0.1:8000 and click **Load sample tickets**. The shop, its customers and their orders are fake.

## Demo without an API key

The demo is the same UI over recorded runs of the real agent. It is a static site with no backend; you need Node 22 or newer.

```sh
cd web
npm ci
npm run build:demo
npx vite preview --outDir dist-demo
```

`web/dist-demo` can be put on any static host. To record the runs again, run `uv run python scripts/record_demo.py`.

## How it works

```mermaid
flowchart LR
    email([Customer email]) --> extract[Extract the request]
    extract --> lookup[Look up order and shipment<br/><i>MCP</i>]
    lookup --> check[Check eligibility<br/><i>MCP, plain code</i>]
    check --> draft[Retrieve policy, write reply<br/><i>RAG</i>]
    draft --> approval{{Wait for a human<br/>or a rule}}
    approval -->|approve| execute[Refund or complaint,<br/>then email<br/><i>MCP, idempotent</i>]
    approval -->|reject| stop([Nothing happens])
```

The model reads the message and writes text. Whether a return is allowed, which order belongs to whom and how much is refunded is decided by ordinary code behind the MCP server.

| Path | What is there |
| --- | --- |
| `src/aiop/agent` | LangGraph graph, prompts, model adapter |
| `src/aiop/mcp` | MCP server over the shop |
| `src/aiop/shop` | Fake shop on SQLite: orders, shipments, refunds, complaints |
| `src/aiop/approvals.py` | Human approvals, built on [langgraph-countersign](https://github.com/jantursky/countersign) |
| `knowledge` | Terms, complaints policy and FAQ the agent cites |
| `evals` | Test tickets and judge calibration cases |
| `web` | Vue 3 + TypeScript UI |

## Evals

```sh
uv run aiop eval
uv run aiop eval --model gpt-4.1-mini --label "cheaper model"
```

Results from 16 December 2026, same code, same 55 tickets:

| Model | Passed | Cost per ticket | Median time |
| --- | --- | --- | --- |
| `gpt-5.4-mini` | 55 / 55 | $0.0015 | 3.4 s |
| `gpt-4.1-mini` | 46 / 55 | $0.0006 | 3.9 s |

Read these as a regression test. The tickets were written for this project, the prompts were improved after failures on this same set, and the judge that checks reply text is itself a model (it gets 16 of 16 calibration cases right). They are not an estimate of accuracy on real support mail.

![Two eval runs compared side by side](.github/assets/screenshots/evals.png)

## Security notes

This is a demonstration project over a fake shop. What it does about an untrusted customer message:

- Refund limits, the return window and order ownership are enforced by the server. A prompt cannot change them.
- The model that writes the reply gets structured facts and policy passages. It never sees the raw customer message.
- Refunds, complaints and emails carry idempotency keys, so a retry or a double click does not repeat them.

What it does **not** do, and what you would need before pointing it at a real shop:

- **The sender address is taken as the customer's identity.** `From:` headers on real email can be forged. Add real sender verification first.
- **There is no login.** The UI and API are meant to listen on 127.0.0.1 only. Do not expose them.
- **Automatic rules send model-written text that nobody has read.** Sources are verified, the wording around them is not.
- **Payments and email are fake.** There is no payment provider or mail server behind the tools.

## Development

Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22+.

```sh
docker compose up -d db          # Postgres with pgvector
uv sync
(cd web && npm ci && npm run build)
uv run aiop serve                # UI on http://127.0.0.1:8000

uv run pytest
(cd web && npm test)

uv run aiop run tickets/01-small-shoes.txt   # one ticket in the terminal
uv run aiop reset                            # reseed the shop, delete all tickets
uv run aiop migrate                          # once, for a database from before langgraph-countersign
```

Any OpenAI-compatible provider with tool calling can be used through `OPENAI_BASE_URL` and `AIOP_MODEL`. Citations also need an embeddings endpoint.

## License

[MIT](LICENSE)
