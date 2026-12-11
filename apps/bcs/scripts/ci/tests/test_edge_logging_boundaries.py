"""Negative controls for relationship logging architecture checks."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "check-edge-logging-boundaries.py"
SPEC = importlib.util.spec_from_file_location("edge_logging_boundaries", SCRIPT)
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)


class EdgeLoggingBoundaries(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.leaf = "crates/auxiliary/bcs-edge-log-context/Cargo.toml"
        self.api = "crates/service-api/bcs-service-api/"
        self.core = "crates/services/bcs-edge-permission/src/directed.rs"
        self.app = "crates/application/v1/bcs-app-directed-edge/Cargo.toml"
        self.write(self.leaf, '[dependencies]\ntokio = "1"\n')
        self.write(self.api + "Cargo.toml", "[dependencies]\n")
        self.write(self.api + "src/types/directed_edge.rs", "pub struct DirectedEdgeCommand {}")
        self.write(self.api + "src/application/v1/directed_edge.rs", "pub struct DirectedEdgeRequest {}")
        self.write(self.core, "pub struct DirectedEdgeCore {}")
        self.write(self.app, '[dependencies]\nbcs-service-api = {}\n')

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_clean_boundary(self):
        self.assertEqual(CHECK.violations(self.root), [])

    def test_leaf_cannot_depend_on_business_or_tracing_implementation(self):
        self.write(self.leaf, '[dependencies]\nbcs-service-api = {}\nbcs-network-tracing = {}\n')
        self.assertTrue(CHECK.violations(self.root))

    def test_contract_cannot_reexport_context(self):
        self.write(self.api + "src/types/edge_log.rs", "pub struct EdgeLogContext {}")
        self.assertTrue(CHECK.violations(self.root))

    def test_business_command_cannot_require_log_identifiers(self):
        self.write(self.api + "src/types/directed_edge.rs", "pub struct Command { pub trace_id: String }")
        self.assertTrue(CHECK.violations(self.root))

    def test_core_cannot_own_application_facade(self):
        self.write(self.core, "use bcs_service_api::application::v1::DirectedEdgeService;")
        self.assertTrue(CHECK.violations(self.root))

    def test_application_cannot_select_concrete_store(self):
        self.write(self.app, '[dependencies]\nbcs-edge-permission-store = {}\n')
        self.assertTrue(CHECK.violations(self.root))


if __name__ == "__main__":
    unittest.main()
