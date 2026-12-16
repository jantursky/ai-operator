FROM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
COPY knowledge ./knowledge
COPY tickets ./tickets
COPY evals/cases.jsonl evals/judge_cases.jsonl ./evals/
COPY --from=web /web/dist ./web/dist
RUN useradd --create-home app && mkdir /data evals/results && chown app /data evals/results
USER app
ENV PATH=/app/.venv/bin:$PATH AIOP_DB=/data/shop.db
EXPOSE 8000
# 0.0.0.0 is inside the container only; compose publishes the port on 127.0.0.1.
CMD ["aiop", "serve", "--host", "0.0.0.0"]
