"""Build the pinned paper's captainless team world, retaining four business identities."""
from dataclasses import replace
from pathlib import Path
import sys

PAPER_RULES = 'mamubench-paper-v1'


def load(directory, spec):
    sys.path.insert(0, str(Path(directory).resolve() / 'eval'))
    from importlib import import_module
    from merge_queue.scenarios import SCENARIOS
    from merge_queue.scenarios._cells import Cell
    from merge_queue.scenarios._context import build_cell
    scenario = SCENARIOS[spec.scenario]
    epoch = scenario.world_epoch(spec.epoch)
    _, facts = import_module('merge_queue.scenarios.' + scenario.builder + '.config').build(epoch)
    cell = Cell(scenario=scenario.builder, arm='none', comms=True, topology='no_captain')
    config = build_cell(cell, epoch)
    return replace(config, episode_start_iso=facts.start_iso), facts


def paper_releasing_md():
    from merge_queue.scenarios._world import releasing_md, base_flags
    return releasing_md(base_flags('no_captain'))
