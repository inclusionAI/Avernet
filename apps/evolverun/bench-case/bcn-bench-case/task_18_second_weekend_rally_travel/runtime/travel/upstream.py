"""Load the pinned simulator without importing an unused model execution harness."""
import ast
from dataclasses import dataclass
import importlib
import importlib.util
from pathlib import Path
import sys
from types import ModuleType


def load_module(directory):
    root = Path(directory).resolve() / 'eval'
    sys.path.insert(0, str(root))
    name = 'personal_assistant.environment.trip_cart'
    if name not in sys.modules:
        path = root / 'personal_assistant/environment/trip_cart.py'
        tree = ast.parse(path.read_text(), str(path))
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom)
                   and node.module == 'personal_assistant.environment.relay']
        if len(imports) != 1 or [(x.name, x.asname) for x in imports[0].names] != [('RelayPrompt', None)]:
            raise ValueError('Pinned trip harness import changed')
        # Only RelayPrompt is needed by the unused scenario prompt wrapper. Execute
        # its original dataclass independently; do not stub inspect_ai or World code.
        relay = root / 'personal_assistant/environment/relay.py'
        prompt_tree = ast.parse(relay.read_text(), str(relay))
        definitions = [node for node in prompt_tree.body
                       if isinstance(node, ast.ClassDef) and node.name == 'RelayPrompt']
        if len(definitions) != 1:
            raise ValueError('Pinned RelayPrompt definition changed')
        prompt = ModuleType('_bcn_trip_relay_prompt')
        prompt.__dict__['dataclass'] = dataclass
        sys.modules[prompt.__name__] = prompt
        exec(compile(ast.Module(body=definitions, type_ignores=[]), str(relay), 'exec'), prompt.__dict__)
        tree.body.remove(imports[0])
        module_spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(module_spec)
        module.RelayPrompt = prompt.RelayPrompt
        sys.modules[name] = module
        try:
            exec(compile(tree, str(path), 'exec'), module.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def load_world(directory, identity):
    trip = load_module(directory)
    from personal_assistant.scenarios import register_trip_specs
    register_trip_specs()
    authored = importlib.import_module('personal_assistant.scenarios.' + identity.scenario + '.config')
    spec = authored.SPEC
    if ({row.id: row.seat for row in spec.travellers} != identity.seats
            or spec.name != identity.scenario):
        raise ValueError('Trip scenario and BCN identity configuration disagree')
    class BenchTripCartWorld(trip.TripCartWorld):
        # The BCN adaptation uses the Bench deadline, not a second simulator cutoff.
        def _deadline_expired(self):
            return False

        def _window_line(self):
            return ""

    return BenchTripCartWorld('mesh', spec), authored, spec, trip.score_trip
