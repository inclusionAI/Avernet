"""Host-only controls; never copied into an Agent profile."""
import argparse
from pathlib import Path
import sys
CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))
from task_18_second_weekend_rally_travel.runtime.travel.controls import run
from task_18_second_weekend_rally_travel.runtime.travel_lib.backend import TravelBackend
from task_18_second_weekend_rally_travel.runtime.travel_lib.upstream import load_world

def backend(upstream, directory):
    return TravelBackend(*load_world(upstream), directory)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--upstream', type=Path, required=True)
    args = parser.parse_args()
    run(CASE, backend, args.upstream)
