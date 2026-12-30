"""ClawWeb Simulator transport and the shared E2E evidence fixtures."""

import os
import sys
from pathlib import Path

import httpx
import pytest

_HARNESS = str(Path(__file__).resolve().parents[4] / "tests" / "e2e")
if _HARNESS not in sys.path:
    sys.path.insert(0, _HARNESS)

from avernet_e2e import plugin  # noqa: E402
from avernet_e2e.recorder import AssertionRecord  # noqa: E402

pytest_configure = plugin.pytest_configure
sim_api = plugin.sim_api
resource_registry = plugin.resource_registry
e2e_recorder = plugin.e2e_recorder


@pytest.fixture
def clawweb_sim_client(e2e_recorder, resource_registry):
    url = os.environ.get("SIM_CLAWWEB_URL", "").strip().rstrip("/")
    if not url:
        reason = "SIM_CLAWWEB_URL is required for the ClawWeb Simulator"
        e2e_recorder.mark_not_run(reason)
        pytest.skip(reason)

    client = httpx.Client(base_url=url, timeout=15.0, trust_env=False)
    resource_registry.register("http-client", "clawweb", client.close)
    return client


def pytest_runtest_makereport(item, call):
    # A missing response field or transport exception after a successful check
    # must not leave the recorder with only passing assertions.
    if call.when != "call" or call.excinfo is None:
        return
    recorder = item.funcargs.get("e2e_recorder")
    if recorder and recorder.compute_business_status() == "PASS":
        recorder.assertions.append(
            AssertionRecord("request and response contract", False, "success", call.excinfo.typename)
        )
