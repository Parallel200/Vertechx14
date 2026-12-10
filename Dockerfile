FROM ghcr.io/astral-sh/uv:0.11.32 AS uv
FROM python:3.12-slim

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY ghostpaper/ ./ghostpaper/
COPY profiles/ ./profiles/
RUN uv sync --locked --no-dev \
    && useradd --create-home --uid 10001 ghostpaper \
    && install -d -o ghostpaper -g ghostpaper /app/data

USER ghostpaper
ENTRYPOINT ["uvicorn"]
CMD ["ghostpaper.board.app:app", "--host", "0.0.0.0", "--port", "8000"]
