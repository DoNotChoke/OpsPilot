# One image recipe for every Python service: docker build --build-arg SERVICE=opsdata_mcp .
FROM python:3.12.16-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY services services
ARG SERVICE
RUN uv sync --locked --no-dev --package "$(echo "$SERVICE" | tr _ -)"
# Files that a service needs besides its code, such as a model.
COPY docs/runbooks docs/runbooks
RUN mkdir assets && if [ -f services/$SERVICE/assets.py ]; then \
    .venv/bin/python -m services.$SERVICE.assets assets; fi

FROM python:3.12.16-slim-trixie
ARG SERVICE
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 SERVICE=$SERVICE
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY --from=build /app/assets assets
COPY services/common services/common
COPY services/$SERVICE services/$SERVICE
USER 65532
CMD ["sh", "-c", "exec python -m services.$SERVICE"]
