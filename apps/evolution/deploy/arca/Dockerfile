# Supply a clean, envd-enabled linux/amd64 terminal image, not a Bot/Engine image.
ARG ARCA_TERMINAL_BASE
ARG UV_BASE
FROM ${UV_BASE} AS uv-bin
FROM ${ARCA_TERMINAL_BASE} AS build
USER root
COPY --from=uv-bin /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/rsi-python UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy
WORKDIR /workspace/apps/evolution
COPY packages/genome-contracts /workspace/packages/genome-contracts
COPY apps/evolution/pyproject.toml apps/evolution/uv.lock ./
COPY apps/evolution/src ./src
RUN uv python install 3.12.12 && uv sync --managed-python --python 3.12.12 --frozen --no-dev --no-editable

# Same libc/architecture as builder; keep platform USER, WORKDIR, CMD and ENTRYPOINT.
FROM ${ARCA_TERMINAL_BASE}
COPY --from=build /opt/rsi-python /opt/rsi-python
COPY --from=build /opt/venv /opt/venv
RUN /opt/venv/bin/python -c 'import ssl, pydantic_core, avernet_evolution.plugins.offline_step'
