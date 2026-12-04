ARG WORKER_BASE
FROM ${WORKER_BASE}
COPY persona_heading.py evaluator.json /opt/evaluator/
ENV PYTHONPATH=/opt/evaluator EVOLUTION_EVALUATOR_MANIFEST=/opt/evaluator/evaluator.json
# The execution plane mounts only the assigned revision's read-only inputs here.
WORKDIR /input
ENTRYPOINT ["python", "-m", "avernet_evolution.plugins.evaluation_worker"]
