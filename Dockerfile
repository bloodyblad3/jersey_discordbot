FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src

RUN groupadd --gid 10001 jersey \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin jersey \
    && mkdir -p /app/data /app/backups \
    && chown -R 10001:10001 /app

ENV PYTHONPATH=/app/src
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

USER 10001:10001

CMD ["uv", "run", "--no-sync", "python", "-m", "jersey"]
