FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --no-cache

RUN useradd --uid 1000 --no-create-home browser && install -d -o browser -m 700 /config
USER browser
ENV XDG_CONFIG_HOME=/config
VOLUME /config
EXPOSE 8090

# Port publishing cannot reach a server bound to the container's loopback.
CMD ["/app/.venv/bin/s3-browser", "--host", "0.0.0.0"]
