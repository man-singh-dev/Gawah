FROM ghcr.io/astral-sh/uv:0.12.17 AS uv

FROM python:3.14.11-slim-trixie AS base
COPY --from=uv /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
ENV PATH="/app/.venv/bin:$PATH"

# Test tools live in their own stage, so the running app does not contain them.
FROM base AS test
RUN uv sync --locked --no-cache
COPY . .
CMD ["sh", "-c", "mypy && pytest"]

FROM base AS runtime
COPY gawah ./gawah
COPY migrations ./migrations
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin gawah
USER gawah
ENTRYPOINT ["python", "-m", "gawah"]
CMD ["api"]
