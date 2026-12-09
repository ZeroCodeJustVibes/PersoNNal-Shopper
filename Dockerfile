FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1

# dependencies first (cached layer), then the app itself
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project
COPY README.md ./
COPY app ./app
RUN uv sync --locked

RUN useradd -m shopper && mkdir -p /app/data && chown shopper /app/data

# Optional: Claude Code CLI, to use a Claude Pro/Max subscription as AI provider.
# Log-in inside the container: set CLAUDE_CODE_OAUTH_TOKEN (create it on your PC with `claude setup-token`).
ARG INSTALL_CLAUDE_CODE=true
RUN if [ "$INSTALL_CLAUDE_CODE" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/* && \
      su shopper -c "curl -fsSL https://claude.ai/install.sh | bash" ; \
    fi

USER shopper
ENV PATH="/app/.venv/bin:/home/shopper/.local/bin:$PATH"
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')" || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
