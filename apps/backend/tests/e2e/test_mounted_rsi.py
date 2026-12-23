"""Signed requests must not reach a worker on a deployment without a mounted runtime."""

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-RSI-MOUNT-001",
    suite="backend-mounted-rsi",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/rsi/inputs",
        "POST /openapi/v1/rsi/inputs",
        "GET /openapi/v1/rsi/inputs/{input_id}",
        "DELETE /openapi/v1/rsi/inputs/{input_id}",
        "GET /openapi/v1/rsi/strategies",
        "POST /openapi/v1/rsi/strategies",
        "GET /openapi/v1/rsi/strategies/{sid}",
        "GET /openapi/v1/rsi/strategies/{sid}/versions",
        "POST /openapi/v1/rsi/strategies/{sid}/versions",
        "GET /openapi/v1/rsi/strategies/{sid}/versions/{version}",
        "GET /openapi/v1/rsi/strategies/{sid}/releases/{release_id}",
        "GET /openapi/v1/rsi/strategies/{sid}/metrics",
        "POST /openapi/v1/rsi/strategies/{sid}:rollback",
        "POST /openapi/v1/rsi/strategies/{sid}:enable",
        "POST /openapi/v1/rsi/strategies/{sid}:disable",
        "GET /openapi/v1/rsi/runs",
        "POST /openapi/v1/rsi/runs",
        "GET /openapi/v1/rsi/runs/{rid}",
        "GET /openapi/v1/rsi/runs/{rid}/events",
        "GET /openapi/v1/rsi/runs/{rid}/resources",
        "GET /openapi/v1/rsi/runs/{rid}/strategy-input",
        "GET /openapi/v1/rsi/runs/{rid}/strategy-output",
        "GET /openapi/v1/rsi/runs/{rid}/candidates",
        "GET /openapi/v1/rsi/runs/{rid}/candidates/{cid}",
        "GET /openapi/v1/rsi/runs/{rid}/candidates/{cid}/diff",
        "GET /openapi/v1/rsi/runs/{rid}/artifacts",
        "GET /openapi/v1/rsi/runs/{rid}/artifacts/{aid}",
        "POST /openapi/v1/rsi/runs/{rid}:cancel",
        "POST /openapi/v1/rsi/runs/{rid}:retry",
        "POST /openapi/v1/rsi/runs/{rid}:clone",
        "GET /openapi/v1/rsi/runs/{rid}/result",
        "POST /openapi/v1/rsi/runs/{rid}/review",
        "GET /openapi/v1/rsi/runs/{rid}/delivery",
        "POST /openapi/v1/rsi/runs/{rid}:create-pr",
        "POST /openapi/v1/rsi/runs/{rid}:apply",
        "GET /openapi/v1/rsi/bot/benchmarks",
        "POST /openapi/v1/rsi/bot/benchmarks",
        "GET /openapi/v1/rsi/bot/benchmarks/{name}",
        "GET /openapi/v1/rsi/bot/benchmarks/{name}/versions/{version}",
        "POST /openapi/v1/rsi/bot/benchmarks/{name}:activate",
        "GET /openapi/v1/rsi/bot/evaluators",
        "POST /openapi/v1/rsi/bot/evaluators",
        "GET /openapi/v1/rsi/bot/evaluators/{name}",
        "GET /openapi/v1/rsi/bot/evaluators/{name}/versions/{version}",
        "POST /openapi/v1/rsi/bot/evaluators/{name}:activate",
        "GET /openapi/v1/rsi/evaluators",
        "GET /openapi/v1/rsi/evaluation-profiles",
        "GET /openapi/v1/rsi/runs/{rid}/evaluations",
        "POST /openapi/v1/rsi/runs/{rid}/evaluations",
        "GET /openapi/v1/rsi/evaluations/{eid}",
        "GET /openapi/v1/rsi/evaluations/{eid}/cases",
        "GET /openapi/v1/rsi/evaluations/{eid}/cases/{case_id}",
        "GET /openapi/v1/rsi/evaluations/{eid}/comparison",
        "POST /openapi/v1/rsi/evaluations/{eid}:retry",
        "POST /openapi/v1/rsi/evaluations/{eid}:cancel",
    ],
    summary="Reject signed mounted operations before resource lookup on an unconfigured deployment",
)
def test_unconfigured_mount_is_closed(signed_api, e2e_recorder, resource_registry):
    call, _ = signed_api
    operations = [
        "GET /openapi/v1/rsi/inputs",
        "POST /openapi/v1/rsi/inputs",
        "GET /openapi/v1/rsi/inputs/sample",
        "DELETE /openapi/v1/rsi/inputs/sample",
        "GET /openapi/v1/rsi/strategies",
        "POST /openapi/v1/rsi/strategies",
        "GET /openapi/v1/rsi/strategies/sample",
        "GET /openapi/v1/rsi/strategies/sample/versions",
        "POST /openapi/v1/rsi/strategies/sample/versions",
        "GET /openapi/v1/rsi/strategies/sample/versions/sample",
        "GET /openapi/v1/rsi/strategies/sample/releases/sample",
        "GET /openapi/v1/rsi/strategies/sample/metrics",
        "POST /openapi/v1/rsi/strategies/sample:rollback",
        "POST /openapi/v1/rsi/strategies/sample:enable",
        "POST /openapi/v1/rsi/strategies/sample:disable",
        "GET /openapi/v1/rsi/runs",
        "POST /openapi/v1/rsi/runs",
        "GET /openapi/v1/rsi/runs/sample",
        "GET /openapi/v1/rsi/runs/sample/events",
        "GET /openapi/v1/rsi/runs/sample/resources",
        "GET /openapi/v1/rsi/runs/sample/strategy-input",
        "GET /openapi/v1/rsi/runs/sample/strategy-output",
        "GET /openapi/v1/rsi/runs/sample/candidates",
        "GET /openapi/v1/rsi/runs/sample/candidates/sample",
        "GET /openapi/v1/rsi/runs/sample/candidates/sample/diff",
        "GET /openapi/v1/rsi/runs/sample/artifacts",
        "GET /openapi/v1/rsi/runs/sample/artifacts/sample",
        "POST /openapi/v1/rsi/runs/sample:cancel",
        "POST /openapi/v1/rsi/runs/sample:retry",
        "POST /openapi/v1/rsi/runs/sample:clone",
        "GET /openapi/v1/rsi/runs/sample/result",
        "POST /openapi/v1/rsi/runs/sample/review",
        "GET /openapi/v1/rsi/runs/sample/delivery",
        "POST /openapi/v1/rsi/runs/sample:create-pr",
        "POST /openapi/v1/rsi/runs/sample:apply",
        "GET /openapi/v1/rsi/bot/benchmarks",
        "POST /openapi/v1/rsi/bot/benchmarks",
        "GET /openapi/v1/rsi/bot/benchmarks/sample",
        "GET /openapi/v1/rsi/bot/benchmarks/sample/versions/1",
        "POST /openapi/v1/rsi/bot/benchmarks/sample:activate",
        "GET /openapi/v1/rsi/bot/evaluators",
        "POST /openapi/v1/rsi/bot/evaluators",
        "GET /openapi/v1/rsi/bot/evaluators/sample",
        "GET /openapi/v1/rsi/bot/evaluators/sample/versions/1",
        "POST /openapi/v1/rsi/bot/evaluators/sample:activate",
        "GET /openapi/v1/rsi/evaluators",
        "GET /openapi/v1/rsi/evaluation-profiles",
        "GET /openapi/v1/rsi/runs/sample/evaluations",
        "POST /openapi/v1/rsi/runs/sample/evaluations",
        "GET /openapi/v1/rsi/evaluations/sample",
        "GET /openapi/v1/rsi/evaluations/sample/cases",
        "GET /openapi/v1/rsi/evaluations/sample/cases/sample",
        "GET /openapi/v1/rsi/evaluations/sample/comparison",
        "POST /openapi/v1/rsi/evaluations/sample:retry",
        "POST /openapi/v1/rsi/evaluations/sample:cancel",
    ]
    for operation in operations:
        method, path = operation.split()
        response = call(method, path, None, raw=True)
        if method == "POST" and response.is_success:
            # If admission regresses, retire any resource created before failing the test.
            data = response.json().get("data") or {}
            if rid := data.get("evaluation_id") or data.get("run_id"):
                resource_registry.register(
                    "mounted run",
                    rid,
                    lambda rid=rid: call(
                        "POST", f"/openapi/v1/rsi/runs/{rid}:cancel", None, raw=True
                    ),
                )
            if iid := data.get("input_id"):
                resource_registry.register(
                    "mounted input",
                    iid,
                    lambda iid=iid: call(
                        "DELETE", f"/openapi/v1/rsi/inputs/{iid}", None, raw=True
                    ),
                )
        assert response.status_code == 404, operation
        e2e_recorder.expect(operation, response.json()["message"], "resource_not_found")
