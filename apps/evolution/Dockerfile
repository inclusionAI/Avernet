# Build from repository root: docker build -f apps/evolution/Dockerfile .
ARG PYTHON_BASE=python:3.12-slim
ARG UV_BASE=ghcr.io/astral-sh/uv:0.13.5
FROM ${UV_BASE} AS uv-bin
FROM ${PYTHON_BASE} AS build
COPY --from=uv-bin /uv /bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy
WORKDIR /workspace/apps/evolution
COPY packages/genome-contracts /workspace/packages/genome-contracts
COPY apps/evolution/pyproject.toml apps/evolution/uv.lock ./
COPY apps/evolution/src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM ${PYTHON_BASE} AS installed
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN groupadd --gid 10001 evolution && useradd --uid 10001 --gid evolution --create-home evolution \
    && mkdir -p /var/lib/evolution && chown evolution:evolution /var/lib/evolution
COPY --from=build /opt/venv /opt/venv
WORKDIR /var/lib/evolution
USER evolution

# Build with --target worker-base; plugin images add their own locked dependencies and manifest.
FROM installed AS worker-base
ENTRYPOINT ["python", "-m", "avernet_evolution.plugins.entrypoint"]

# Deploy this target separately; only the host talks to the ARCA HTTP API.
FROM installed AS execution-agent
ENTRYPOINT ["python", "-m", "avernet_evolution.plugins.arca_agent"]

# Keep the default target unchanged until the control-plane cutover.
FROM installed AS runtime
EXPOSE 8091
ENTRYPOINT ["evolution", "serve"]
