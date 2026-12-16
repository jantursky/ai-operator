<p align="center">
  <img src=".github/assets/banner.svg" alt="AI operator: ai does the work. you approve." width="420">
</p>

# AI operator

A customer support agent for an online shop. It reads the ticket, looks up the order, checks the policy, drafts the reply and prepares the refund, then stops until a human approves, edits or rejects it.

```sh
docker compose up
```

Open http://127.0.0.1:8000. The agent needs `OPENAI_API_KEY` in `.env`.
