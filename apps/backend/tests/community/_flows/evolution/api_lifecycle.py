"""Discover an RSI plugin pair, submit a saved Bot binding and read the queued run."""

from tests.community.framework.flow import FlowCase, FlowStep

_BASE = "/openapi/v1/bots/{bot_id}/evolution"
_QUERY = {"entity_id": "{entity_id}", "user_id": "{user_id}"}

EVOLUTION_SUBMIT_FLOW = FlowCase(
    name="evolution-catalog-to-queued-run",
    covers=["evolution_catalog", "evolution_bindings", "evolution_runs"],
    steps=[
        FlowStep(
            method="GET",
            path=_BASE + "/strategies",
            query=_QUERY,
            extract={
                "strategy_id": "data.strategies.0.id",
                "strategy_version": "data.strategies.0.version",
            },
        ),
        FlowStep(
            method="GET",
            path=_BASE + "/evaluators",
            query=_QUERY,
            extract={
                "evaluator_id": "data.evaluators.0.id",
                "evaluator_version": "data.evaluators.0.version",
            },
        ),
        FlowStep(
            method="GET",
            path=_BASE + "/bindings",
            query=_QUERY,
            expect={"data": {"state": "draft", "bindings": [{"id": "smoke"}]}},
        ),
        FlowStep(
            method="POST",
            path=_BASE + "/runs",
            query=_QUERY,
            body={"binding_id": "smoke"},
            expect_status=202,
            extract={"run_id": "data.run"},
        ),
        FlowStep(
            method="GET",
            path=_BASE + "/runs/{run_id}",
            query=_QUERY,
            expect={
                "data": {
                    "run": {
                        "status": "queued",
                        "binding_id": "smoke",
                        "stage": "parent",
                    }
                }
            },
            extract={
                "pinned_strategy": "data.run.strategy",
                "pinned_evaluator": "data.run.evaluator",
            },
        ),
    ],
)
