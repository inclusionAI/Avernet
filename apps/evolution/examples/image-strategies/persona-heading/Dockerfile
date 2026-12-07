# Build context: this directory. The pinned base must already contain the v1 image runner.
ARG WORKER_BASE
FROM ${WORKER_BASE}
COPY heading_strategy.py strategy.json /opt/strategy/
ENV PYTHONPATH=/opt/strategy EVOLUTION_STRATEGY_MANIFEST=/opt/strategy/strategy.json
ENTRYPOINT ["python", "-m", "avernet_evolution.plugins.offline_step"]
